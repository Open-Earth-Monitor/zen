"""The old API, /api/deposit/depositions."""

import contextlib
import hashlib
import os
import re
import socket
import tempfile
import threading
import traceback
import unittest
from datetime import datetime, timedelta
from random import Random
from unittest.mock import patch

from tests.fake_service import TOKEN, FakeService
from zen.api import APIResponseError, APIZenodo, Depositions, Zenodo
from zen.dataset import Deposition, LocalFile, LocalFiles
from zen.errors import UploadError
from zen.http import connection_errors, send
from zen.metadata import Dataset, Metadata

# What a publish needs, with the title
FIELDS = {
    'upload_type': 'dataset',
    'description': 'A description',
    'creators': [{'name': 'Silva, Ana'}],
}
# What the error of an answer that is not JSON says
NOT_EXPECTED = r'(?i)did not answer as expected'
# What a download that is cut, or that has another checksum, may raise
DOWNLOAD_ERRORS = (*connection_errors, UploadError, ValueError)


class _Cut:
    """The output of a handler that writes the headers, half of the body, and closes."""

    def __init__(self, real, connection):
        self.real, self.connection, self.calls = real, connection, 0

    def write(self, data):
        self.calls += 1
        if self.calls == 1:  # The headers
            return self.real.write(data)
        self.real.write(data[: len(data) // 2])
        self.connection.shutdown(socket.SHUT_RDWR)
        return len(data)

    def flush(self):
        pass


class DepositTest(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        self.addCleanup(self.service.close)
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tempdir.name)
        self.zen = Zenodo(self.service.url, TOKEN)
        for name in ('a.txt', 'b.txt'):
            self.write(name, f'content of {name}')
        sleep = patch('time.sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        http_sleep = patch('zen.http.sleep')
        self.http_sleep = http_sleep.start()
        self.addCleanup(http_sleep.stop)
        silent = patch('builtins.print')
        silent.start()
        self.addCleanup(silent.stop)

    def write(self, name, text):
        with open(name, 'w') as file:
            file.write(text)
        return name

    def stored(self, dep):
        return self.service.depositions[dep.id]

    def create(self, **metadata):
        return self.zen.depositions.create({'title': 'A title', **FIELDS, **metadata})

    def empty_answer(self, method, end, status):
        """The service does the work of the requests, then answers with no body."""
        self.service.__dict__.pop('route', None)
        route = self.service.route

        def answer(request_method, path, *args):
            result = route(request_method, path, *args)
            if request_method == method and path.endswith(end):
                return status, None
            return result

        self.service.route = answer

    def cut(self, text):
        """The content that is read from a path with `text` is cut: only half of it comes."""
        self.service.__dict__.pop('route', None)
        route = self.service.route

        def answer(method, path, http, *args):
            result = route(method, path, http, *args)
            if method == 'GET' and text in path:
                http.wfile = _Cut(http.wfile, http.connection)
                http.close_connection = True
            return result

        self.service.route = answer


class TestDeposition(DepositTest):
    def test_create(self):
        dep = self.create()
        self.assertEqual((dep.id, dep.title, len(dep), list(dep)), (1, 'A title', 0, []))
        self.assertEqual((dep.doi, dep.concept_id), ('10.5072/zenodo.1', '1001'))
        self.assertTrue(dep.is_editing)
        self.assertFalse(dep.is_published)
        self.assertIs(dep.api, self.zen)
        self.assertIn('A title', repr(dep))

    def test_create_with_metadata(self):
        dep = self.zen.depositions.create(Dataset(title='From metadata'))
        self.assertEqual(self.stored(dep)['metadata']['title'], 'From metadata')
        self.assertEqual(self.stored(dep)['metadata']['upload_type'], 'dataset')
        self.assertEqual(self.zen.depositions.create().title, '')

    def test_retrieve(self):
        dep = self.create()
        for value in (dep, dep.id, dep.data):
            self.assertEqual(self.zen.depositions.retrieve(value).id, dep.id)
        with self.assertRaises(TypeError):
            self.zen.depositions.retrieve('1')
        with self.assertRaises(APIResponseError) as caught:
            self.zen.depositions.retrieve(99)
        self.assertEqual(caught.exception.status_code, 404)

    def test_list_reads_all_the_pages(self):
        for _ in range(5):
            self.create()
        ids = [dep.id for dep in self.zen.depositions.list(size=2, sort='mostrecent')]
        self.assertEqual(ids, [1, 2, 3, 4, 5])
        with self.assertRaises(ValueError):
            self.zen.depositions.list(status='wrong')
        with self.assertRaises(ValueError):
            self.zen.depositions.list(sort='wrong')

    def test_list_reads_all_the_pages_whatever_the_size_of_a_page(self):
        for _ in range(5):
            self.create()
        for size in (1, 2, 5, 10, None):
            with self.subTest(size=size):
                self.service.requests.clear()
                ids = [dep.id for dep in self.zen.depositions.list(size=size)]
                self.assertEqual(ids, [1, 2, 3, 4, 5])
                queries = [r['query'] for r in self.service.sent('GET', '/depositions')]
                if size is not None:
                    self.assertTrue(all(f'size={size}' in query for query in queries), queries)

    def test_the_doc_of_list_says_that_size_is_the_size_of_a_page(self):
        doc = Depositions.list.__doc__
        found = re.search(r'size \(.*?\):(.*?)all_versions', doc, re.S)
        self.assertIn('page', found.group(1).lower())
        self.assertNotIn('maximum number of depositions to retrieve', doc)

    def test_update(self):
        dep = self.create()
        dep.metadata.title = 'From {first} to {last}'
        dep.update(replacements={'first': 1, 'last': 3})
        self.assertEqual(self.stored(dep)['metadata']['title'], 'From 1 to 3')
        dep.update({'title': 'Other'})
        self.assertEqual(dep.title, 'Other')

    def test_update_needs_the_replacements(self):
        dep = self.create(title='{missing}')
        with self.assertRaises(ValueError):
            dep.update()

    def test_publish_edit_discard_and_new_version(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        self.assertTrue(dep.publish().is_published)
        self.assertFalse(dep.is_editing)
        self.assertTrue(dep.edit().is_editing)
        self.assertFalse(dep.discard().is_editing)
        old = dep.id
        dep.new_version()
        self.assertNotEqual(dep.id, old)
        self.assertEqual(dep.concept_id, '1001')
        self.assertEqual([file.filename for file in dep.files], ['a.txt'])

    def test_a_deposition_without_a_file_or_a_field_is_not_published(self):
        dep = self.create()
        with self.assertRaisesRegex(APIResponseError, 'Missing uploaded files') as caught:
            dep.publish()
        self.assertEqual(caught.exception.status_code, 400)
        for name in ('title', *FIELDS):
            dep = self.create(**{name: ''})
            dep.files.create('a.txt', progress=False)
            with self.subTest(name), self.assertRaisesRegex(APIResponseError, f'metadata.{name}'):
                dep.publish()
            self.assertFalse(self.stored(dep)['submitted'])

    def test_a_published_deposition_is_not_deleted(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        for deposition in (dep.publish(), dep.edit()):
            with self.assertRaises(APIResponseError) as caught:
                deposition.delete()
            self.assertEqual(caught.exception.status_code, 403)
        self.assertIn(dep.id, self.service.depositions)

    def test_delete_and_refresh(self):
        dep = self.create()
        self.stored(dep)['metadata']['title'] = 'Changed'
        self.assertEqual(dep.refresh().title, 'Changed')
        dep.delete()
        self.assertEqual(self.service.depositions, {})

    def test_a_wrong_token(self):
        with self.assertRaises(APIResponseError) as caught:
            Zenodo(self.service.url, 'bad').depositions.create()
        self.assertEqual(caught.exception.status_code, 403)

    def test_invalid_data(self):
        for data in ({'files': []}, {'id': 1}):
            with self.assertRaises(ValueError):
                Deposition(self.zen, data)

    def test_the_types_of_the_low_level_calls(self):
        for call in (
            lambda: self.zen.api.list_depositions('q'),
            lambda: self.zen.api.list_licenses('q'),
            lambda: self.zen.api.list_records('q'),
            lambda: self.zen.api.create_deposition('title'),
            lambda: self.zen.api.update_deposition(1, 'title'),
        ):
            with self.assertRaises(TypeError):
                call()


class TestToken(DepositTest):
    """The token goes in the header, and only to the host of the service."""

    def test_no_request_has_the_token_in_its_address_and_each_has_it_in_the_header(self):
        dep = self.create()
        self.assertEqual(len(list(self.zen.depositions.list())), 1)
        dep.update({'title': 'Other', **FIELDS})
        dep.files.create('a.txt', progress=False)
        os.mkdir('out')
        dep.files[0].download('out')
        dep.publish()
        self.create().delete()
        self.assertGreater(len(self.service.requests), 8)
        for request in self.service.requests:
            with self.subTest(request=f"{request['method']} {request['path']}"):
                self.assertNotIn(TOKEN, request['path'])
                self.assertNotIn(TOKEN, request['query'])
                self.assertNotIn('access_token', request['query'])
                self.assertEqual(request['headers']['Authorization'], f'Bearer {TOKEN}')

    def test_a_connection_error_does_not_show_the_token(self):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            url = f'http://127.0.0.1:{free.getsockname()[1]}'
        with self.assertRaises(Exception) as caught:
            Zenodo(url, TOKEN).depositions.create()
        text = ''.join(traceback.format_exception(caught.exception))
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(TOKEN, repr(caught.exception))

    def test_a_request_to_another_host_does_not_carry_the_token(self):
        other = FakeService()
        self.addCleanup(other.close)
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        with self.assertRaises(APIResponseError):
            self.zen.api.retrieve_deposition_file(
                other.url + '/api/deposit/depositions/1/files/f-a'
            )
        file = dep.files[0]
        file['links']['download'] = other.url + '/api/deposit-files/1/a.txt/draft/files'
        with contextlib.suppress(Exception):
            file.download('.')
        self.assertGreaterEqual(len(other.requests), 2)
        for request in other.requests:
            self.assertNotIn('Authorization', request['headers'])
            self.assertNotIn(TOKEN, request['path'] + request['query'])
            self.assertNotIn('access_token', request['query'])

    def test_a_request_to_the_same_host_with_another_scheme_does_not_carry_the_token(self):
        https = self.service.url.replace('http://', 'https://')
        with patch('zen.api.send') as send:
            send.return_value.status_code = 200
            self.zen.api.retrieve_deposition_file(https + '/api/deposit/depositions/1/files/f-a')
        (call,) = send.call_args_list
        self.assertTrue(call.args[1].startswith('https://'))
        self.assertNotIn('Authorization', call.kwargs['headers'] or {})
        self.assertNotIn('access_token', call.kwargs['params'] or {})

    def test_a_request_to_the_service_gets_the_token_in_the_header(self):
        with patch('zen.api.send') as send:
            send.return_value.status_code = 200
            self.zen.api.retrieve_deposition_file(self.service.url + '/api/deposit/depositions/1')
        headers = send.call_args.kwargs['headers']
        self.assertEqual(headers['Authorization'], f'Bearer {TOKEN}')

    def test_url_token_still_gives_the_address_with_the_token(self):
        url = self.zen.api.url_token('http://example.com/file')
        self.assertTrue(url.startswith('http://example.com/file?'))
        self.assertIn(f'access_token={TOKEN}', url)


class TestDepositionFiles(DepositTest):
    names = (
        'a?b.txt',
        'a#b.txt',
        '%41.txt',
        'a%3Fb.txt',
        '100%.txt',
        'a b.txt',
        'é.txt',
        'a+b.txt',
    )

    def test_create(self):
        files = self.create().files
        files.create('a.txt', progress=False)
        files.create('b.txt', 'other.txt', progress=False)
        self.assertEqual([file.filename for file in files], ['a.txt', 'other.txt'])
        self.assertEqual(files.storage_size, 2 * len('content of a.txt'))
        self.assertIn('other.txt', files)
        self.assertIn(LocalFile('a.txt'), files)
        self.assertNotIn('b.txt', files)
        with self.assertRaises(ValueError):
            files.create('missing.txt')

    def test_create_with_a_progress_bar(self):
        with patch('sys.stderr'):
            self.assertEqual(len(self.create().files.create('a.txt')), 1)

    def test_an_empty_file(self):
        dep = self.create()
        dep.files.create(self.write('empty.txt', ''), progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'empty.txt': b''})

    def test_create_from_a_url(self):
        self.service.public['c.txt'] = b'remote'
        dep = self.create()
        dep.files.create(self.service.url + '/public/c.txt', progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'c.txt': b'remote'})
        self.assertEqual(os.listdir('.zen'), [])

    def test_a_name_is_stored_as_it_is(self):
        for name in self.names:
            with self.subTest(name=name):
                self.write(name, 'text')
                dep = self.create()
                dep.files.create(name, progress=False)
                self.assertEqual(self.stored(dep)['contents'], {name: b'text'})

    def test_a_name_in_bucket_filename_is_stored_as_it_is(self):
        for name in self.names:
            with self.subTest(name=name):
                dep = self.create()
                dep.files.create('a.txt', name, progress=False)
                self.assertEqual(self.stored(dep)['contents'], {name: b'content of a.txt'})

    def test_names_that_differ_after_a_question_mark_or_a_hash_are_two_files(self):
        dep = self.create()
        dep.files.create('a.txt', 'a?b.txt', progress=False)
        dep.files.create('b.txt', 'a#b.txt', progress=False)
        self.assertEqual(
            self.stored(dep)['contents'],
            {'a?b.txt': b'content of a.txt', 'a#b.txt': b'content of b.txt'},
        )

    def test_a_slash_in_bucket_filename_goes_as_before(self):
        dep = self.create()
        with patch('zen.api.send', wraps=send) as sent:
            dep.files.create('a.txt', 'd/a.txt', progress=False)
        addresses = [arg for call in sent.call_args_list for arg in call.args]
        self.assertIn(f'{self.service.url}/api/files/{dep.id}/d/a.txt', addresses)

    def test_a_file_at_a_url_is_stored_under_the_decoded_end_of_its_path(self):
        self.service.public['c d.tif'] = b'remote'
        dep = self.create()
        dep.files.create(self.service.url + '/public/c%20d.tif?download=1', progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'c d.tif': b'remote'})

    def test_a_file_named_by_the_query_of_its_url_keeps_that_name(self):
        self.service.public['get'] = b'remote'
        dep = self.create()
        dep.files.create(self.service.url + '/public/get?file=/d/a.tif', progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'a.tif': b'remote'})

    def test_files_of_a_record_keep_their_names(self):
        self.service.add_record('9', {'title': 'A record'}, {'a b.tif': b'a', 'b.tif': b'b'})
        dep = self.create()
        for name in ('a%20b.tif', 'b.tif'):
            url = f'{self.service.url}/api/records/9/files/{name}/content'
            dep.files.create(url, progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'a b.tif': b'a', 'b.tif': b'b'})

    def test_a_download_that_fails_gives_its_own_error(self):
        dep = self.create()
        with self.assertRaisesRegex(Exception, '404'):
            dep.files.create(self.service.url + '/public/missing.tif', progress=False)

    def test_a_file_that_is_sent_again_has_another_id(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        old = dep.files[0]
        dep.files.create('a.txt', progress=False)
        with self.assertRaises(APIResponseError) as caught:
            old.delete()
        self.assertEqual(caught.exception.status_code, 404)
        dep.files[0].delete()
        self.assertEqual(len(dep.files.list()), 0)

    def test_the_list_is_updated_after_an_upload(self):
        for name, read in (
            ('len', len),
            ('iter', lambda files: len([f for f in files])),
            ('in', lambda files: 'a.txt' in files),
            ('data', lambda files: len(files.data)),
            ('index', lambda files: len(files.index)),
            ('getitem', lambda files: files[0].filename == 'a.txt'),
            ('repr', lambda files: '1 file' in repr(files)),
        ):
            with self.subTest(name=name):
                files = self.create().files.create('a.txt', progress=False)
                self.assertEqual(read(files), 1)

    def test_a_gateway_failure_is_not_a_success(self):
        self.service.failures = [('PUT', 'a.txt', 504)]
        with self.assertRaises(APIResponseError):
            self.create().files.create('a.txt', progress=False)

    def test_a_checksum_that_differs_from_the_one_of_the_file_sent_is_an_error(self):
        dep = self.create()
        self.service.failures = [('PUT', 'a.txt', 'corrupt')]
        with self.assertRaisesRegex(UploadError, 'a.txt'):
            dep.files.create('a.txt', progress=False)

    def test_a_file_at_a_url_is_checked_too(self):
        self.service.public['c.txt'] = b'remote'
        dep = self.create()
        self.service.failures = [('PUT', 'c.txt', 'corrupt')]
        with self.assertRaises(UploadError):
            dep.files.create(self.service.url + '/public/c.txt', progress=False)
        self.assertEqual(os.listdir('.zen'), [])

    def test_an_answer_with_the_checksum_of_the_file_is_accepted(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        dep.files.create(self.write('empty.txt', ''), progress=False)
        self.assertEqual(len(dep.files), 2)

    def test_an_answer_with_no_checksum_is_accepted(self):
        deposit_content = self.service._deposit_content

        def without_checksum(*args):
            status, data = deposit_content(*args)
            data.pop('checksum')
            return status, data

        self.service._deposit_content = without_checksum
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'a.txt': b'content of a.txt'})

    def test_a_checksum_with_no_prefix_is_compared_too(self):
        deposit_content = self.service._deposit_content

        def bare(*args):
            status, data = deposit_content(*args)
            data['checksum'] = data['checksum'].removeprefix('md5:')
            return status, data

        self.service._deposit_content = bare
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        self.service.failures = [('PUT', 'b.txt', 'corrupt')]
        with self.assertRaises(UploadError):
            dep.files.create('b.txt', progress=False)

    def test_download(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        os.mkdir('out')
        path = dep.files[0].download('out')
        self.assertEqual(path, os.path.join('out', 'a.txt'))
        with open(path) as file:
            self.assertEqual(file.read(), 'content of a.txt')
        with self.assertRaises(ValueError):
            dep.files[0].download('missing')

    def test_refresh_checksum_and_delete(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        file = dep.files[0]
        checksum = file.checksum
        self.stored(dep)['contents']['a.txt'] = b'changed'
        self.assertNotEqual(file.refresh().checksum, checksum)
        dep.files.delete(file)
        self.assertEqual(len(dep.files), 0)
        dep.files.create('b.txt', progress=False)
        dep.files[0].delete()
        self.assertEqual(len(dep.refresh()), 0)

    def test_the_low_level_calls(self):
        dep = self.create()
        for name in ('a.txt', 'b.txt'):
            dep.files.create(name, progress=False)
        api = self.zen.api
        files = api.list_deposition_files(dep.data)
        self.assertEqual(api.checksum_deposition_file({'checksum': 'md5:123'}), '123')
        self.assertEqual(
            api.checksum_deposition_file(files[0]['links']['self']), files[0]['checksum']
        )
        api.sort_deposition_files(dep.id, files[::-1])
        self.assertEqual([f.filename for f in dep.refresh()], ['b.txt', 'a.txt'])
        with self.assertRaises(ValueError):
            api.sort_deposition_files(dep.id, 'a.txt')


class TestLicenses(DepositTest):
    def test_pages(self):
        page = self.zen.licenses.list()
        self.assertEqual((page.total, len(page), page[0]['id']), (3, 2, 'cc-by-4.0'))
        self.assertEqual([str(item) for item in page], ['cc-by-4.0', 'cc-by-nc-sa-4.0'])
        self.assertIn('cc-by-4.0', repr(page))
        self.assertEqual([item['id'] for item in page.next_page()], ['cc0-1.0'])
        self.assertEqual(len(page.first_page()), 2)

    def test_iterate_over_all_the_pages(self):
        found = [item['id'] for page in self.zen.licenses.list(size=1).pages for item in page]
        self.assertEqual(found, ['cc-by-4.0', 'cc-by-nc-sa-4.0', 'cc0-1.0'])

    def test_retrieve(self):
        entry = {'id': 'cc0-1.0', 'title': {'en': 'Creative Commons Zero v1.0 Universal'}}
        self.service.vocabularies['licenses'] = [{'id': 'cc-by-4.0'}, entry]
        self.assertEqual(self.zen.licenses.retrieve('cc0-1.0'), entry)
        self.assertEqual(self.zen.licenses.retrieve({'id': 'cc0-1.0'}), entry)

    def test_retrieve_an_id_that_the_vocabulary_does_not_have(self):
        for id in ('wrong', 'cc-zero'):
            with self.subTest(id), self.assertRaises(APIResponseError) as caught:
                self.zen.licenses.retrieve(id)
            self.assertEqual(caught.exception.status_code, 404)

    def test_the_number_of_pages_is_a_whole_number_rounded_up(self):
        for size, pages in ((1, 3), (2, 2), (3, 1), (10, 1)):
            with self.subTest(size=size):
                page = self.zen.licenses.list(size=size)
                self.assertIsInstance(page.num_pages, int)
                self.assertEqual(page.num_pages, pages)
                self.assertEqual(len(list(page.pages)), pages)

    def test_the_number_of_pages_is_the_same_from_the_last_page(self):
        page = self.zen.licenses.list(size=2, page=2)
        self.assertEqual((len(page), page.num_pages), (1, 2))
        page = self.zen.licenses.list(page=2)
        self.assertEqual((len(page), page.num_pages), (1, 2))
        self.assertEqual(self.zen.licenses.list().num_pages, 2)

    def test_the_number_of_pages_is_the_same_from_a_page_in_the_middle(self):
        entries = self.service.vocabularies['licenses']
        self.service.vocabularies['licenses'] = (entries * 2)[:5]
        page = self.zen.licenses.list(page=2)
        self.assertEqual((len(page), page.num_pages), (2, 3))

    def test_no_licenses_is_no_pages(self):
        self.service.vocabularies['licenses'] = []
        page = self.zen.licenses.list()
        self.assertEqual((page.total, len(page), page.num_pages), (0, 0, 0))


class TestLocalFiles(DepositTest):
    def dataset(self, *names):
        ds = LocalFiles(list(names or ('a.txt', 'b.txt')), dataset_path='ds.json')
        ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
        return ds.save()

    def uploads(self):
        return [r['path'].split('/')[-1] for r in self.service.sent('PUT')]

    def test_upload_only_what_changed(self):
        ds = self.dataset()
        ds.upload(progress=False)
        self.assertEqual(self.uploads(), ['a.txt', 'b.txt'])
        self.assertEqual(len(ds.deposition.files), 2)
        ds = LocalFiles(['a.txt', 'b.txt'], dataset_path='ds.json')
        ds.set_deposition(self.zen)
        ds.upload(progress=False)
        self.assertEqual(self.uploads(), ['a.txt', 'b.txt'])
        self.write('b.txt', 'another and longer content')
        ds.upload(progress=False)
        self.assertEqual(self.uploads(), ['a.txt', 'b.txt', 'b.txt'])
        ds.upload(progress=False, force=True)
        self.assertEqual(len(self.uploads()), 5)

    def test_transient_failures_are_tried_again(self):
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504), ('PUT', 'a.txt', 'drop')]
        ds.upload(progress=False)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(len(ds.deposition.files), 1)

    def test_max_retries(self):
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 3
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False, max_retries=2)

    def test_a_file_stored_with_another_checksum_is_sent_again(self):
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 'corrupt')]
        ds.upload(progress=False)
        self.assertEqual(self.sleep.call_count, 1)
        self.assertEqual(len(self.service.sent('PUT', 'a.txt')), 2)
        self.assertEqual(self.service.depositions[1]['contents'], {'a.txt': b'content of a.txt'})

    def test_a_file_that_is_always_stored_with_another_checksum_is_an_error(self):
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 'corrupt')] * 3
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False, max_retries=2)
        self.assertEqual(len(self.service.sent('PUT', 'a.txt')), 2)

    def test_a_refused_upload_is_not_tried_again(self):
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 403)]
        with self.assertRaises(APIResponseError):
            ds.upload(progress=False)
        self.sleep.assert_not_called()

    def test_upload_of_a_remote_file(self):
        self.service.public['c.txt'] = b'remote'
        ds = self.dataset(self.service.url + '/public/c.txt')
        ds.upload(progress=False)
        self.assertEqual(self.service.depositions[1]['contents'], {'c.txt': b'remote'})
        self.assertEqual(ds[0].filesize, 6)
        self.assertEqual(ds[0].filedate, '2024-01-02T03:04:05')

    def remote(self, **extra):
        self.service.public['c d.tif'] = b'remote'
        url = self.service.url + '/public/c%20d.tif?download=1'
        return LocalFile({'filename': 'c%20d.tif?download=1', 'links': {'download': url}, **extra})

    def test_a_remote_file_is_stored_as_c_d_tif(self):
        for known in (False, True):
            with self.subTest(checksum_known=known):
                extra = {'checksum': hashlib.md5(b'remote').hexdigest()} if known else {}
                dep = self.create()
                self.remote(**extra).upload(dep, progress=False)
                self.assertEqual(self.stored(dep)['contents'], {'c d.tif': b'remote'})

    def test_a_remote_file_from_its_url_alone_is_stored_as_c_d_tif(self):
        self.service.public['c d.tif'] = b'remote'
        url = self.service.url + '/public/c%20d.tif?download=1'
        dep = self.create()
        LocalFile(url).upload(dep, progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'c d.tif': b'remote'})

    def test_a_remote_file_with_its_own_filename_is_stored_under_it(self):
        for known in (False, True):
            with self.subTest(checksum_known=known):
                self.service.public['c d.tif'] = b'remote'
                url = self.service.url + '/public/c%20d.tif?download=1'
                file = {'filename': 'x.tif', 'links': {'download': url}}
                if known:
                    file['checksum'] = hashlib.md5(b'remote').hexdigest()
                dep = self.create()
                LocalFile(file).upload(dep, progress=False)
                self.assertEqual(self.stored(dep)['contents'], {'x.tif': b'remote'})

    def test_a_folder_in_the_filename_is_refused_before_anything_is_sent(self):
        self.service.public['c.tif'] = b'remote'
        dep = self.create()
        for link in ('a.txt', self.service.url + '/public/c.tif', 'http://h/d/x.tif?d=1'):
            file = LocalFile({'filename': 'd/x.tif', 'links': {'download': link}})
            with self.subTest(link=link), self.assertRaisesRegex(ValueError, 'd/x.tif.*filename'):
                file.upload(dep, progress=False)
        self.assertEqual(self.stored(dep)['contents'], {})

    def test_a_url_whose_name_has_a_folder_is_refused(self):
        for url in ('http://h/a%2Fb.tif', 'http://h/files/a%2Fb.tif/content'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'filename'):
                LocalFile(url)._name_to_send()

    def test_a_name_of_a_url_is_decoded_also_after_a_suffix(self):
        self.service.public['c d.tif'] = b'remote'
        ds = self.dataset(self.service.url + '/public/c%20d.tif')
        ds[0].url = ds[0].url + '/download'
        self.assertEqual(ds[0]._name_to_send(), 'c d.tif')

    def test_files_with_one_name_in_two_folders_take_their_own_names(self):
        files = []
        for name in ('a', 'b'):
            os.mkdir(name)
            self.write(f'{name}/x.tif', name)
            files.append({'filename': f'{name}.tif', 'links': {'download': f'{name}/x.tif'}})
        ds = self.dataset(*files)
        ds.upload(progress=False)
        ds.upload(progress=False)
        contents = {'a.tif': b'a', 'b.tif': b'b'}
        self.assertEqual(self.service.depositions[1]['contents'], contents)
        self.assertEqual(len(self.service.sent('PUT', '.tif')), 2)

    def test_two_files_that_would_take_one_name_are_refused_before_the_upload(self):
        self.service.public['c.tif'] = b'remote'
        url = self.service.url + '/public/c.tif'
        folders = [{'filename': f'{n}/x.tif', 'links': {'download': f'{n}.txt'}} for n in 'ab']
        for files in (folders, [url + '?version=1', url + '?version=2']):
            with self.subTest(files=files):
                if os.path.isfile('ds.json'):
                    os.remove('ds.json')
                ds = self.dataset(*files)
                with self.assertRaisesRegex(ValueError, 'x.tif|c.tif'):
                    ds.upload(progress=False)
        self.assertEqual(self.service.sent('PUT', '.tif'), [])

    def test_files_of_a_record_keep_their_names(self):
        self.service.add_record('9', {'title': 'A record'}, {'a b.tif': b'a', 'b.tif': b'b'})
        url = self.service.url + '/api/records/9/files/'
        ds = self.dataset(url + 'a%20b.tif/content', url + 'b.tif/content')
        self.assertEqual(ds.filenames, ['a b.tif', 'b.tif'])
        ds.upload(progress=False)
        ds.upload(progress=False)
        contents = {'a b.tif': b'a', 'b.tif': b'b'}
        self.assertEqual(self.service.depositions[1]['contents'], contents)
        self.assertEqual(len(self.service.sent('PUT', '.tif')), 2)

    def test_a_dataset_saved_with_the_name_content_takes_the_name_of_the_file(self):
        self.service.add_record('9', {'title': 'A record'}, {'a.tif': b'a'})
        url = self.service.url + '/api/records/9/files/a.tif/content'
        dep = self.create()
        LocalFile({'filename': 'content', 'links': {'download': url}}).upload(dep, progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'a.tif': b'a'})

    def test_a_remote_file_with_a_query_is_sent_once(self):
        self.service.public['c d.tif'] = b'remote'
        ds = self.dataset(self.service.url + '/public/c%20d.tif?download=1')
        ds.upload(progress=False)
        ds.upload(progress=False)
        self.assertEqual(self.service.depositions[1]['contents'], {'c d.tif': b'remote'})
        self.assertEqual(len(self.service.sent('PUT', '.tif')), 1)

    def test_remote_files_named_by_the_query_are_two_files_and_are_sent_once(self):
        self.service.public['get'] = b'remote'
        url = self.service.url + '/public/get?file=/d/'
        ds = self.dataset(url + 'a.tif', url + 'b.tif')
        ds.upload(progress=False)
        ds.upload(progress=False)
        contents = {'a.tif': b'remote', 'b.tif': b'remote'}
        self.assertEqual(self.service.depositions[1]['contents'], contents)
        self.assertEqual(len(self.service.sent('PUT', '.tif')), 2)

    def test_a_change_in_the_end_of_the_url_keeps_the_name(self):
        self.service.public['c d.tif'] = b'remote'
        ds = self.dataset(self.service.url + '/public/c%20d.tif')
        ds.modify_url(suffix='?download=1')
        ds.upload(progress=False)
        self.assertEqual(self.service.depositions[1]['contents'], {'c d.tif': b'remote'})

    def test_a_local_file_with_a_question_mark_is_stored_as_it_is(self):
        self.write('a?b.txt', 'text')
        dep = self.create()
        LocalFile('a?b.txt').upload(dep, progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'a?b.txt': b'text'})

    def test_local_files_with_a_question_mark_and_a_hash_are_two_files(self):
        self.write('a?b.txt', 'one')
        self.write('a#b.txt', 'two')
        ds = self.dataset('a?b.txt', 'a#b.txt')
        ds.upload(progress=False)
        self.assertEqual(
            self.service.depositions[1]['contents'], {'a?b.txt': b'one', 'a#b.txt': b'two'}
        )

    def test_upload_needs_a_deposition(self):
        with self.assertRaises(ValueError):
            LocalFiles(['a.txt']).upload()
        with self.assertRaises(TypeError):
            LocalFile('a.txt').upload('deposition')

    def test_set_deposition(self):
        with self.assertRaises(ValueError):
            LocalFiles(['a.txt']).set_deposition(self.zen)
        with self.assertRaises(ValueError):
            LocalFiles(['a.txt'], dataset_path='new.json').set_deposition(self.zen)
        self.dataset()
        other = self.create()
        with self.assertRaises(ValueError):
            LocalFiles(['a.txt'], dataset_path='ds.json').set_deposition(self.zen, deposition=other)
        ds = LocalFiles(['a.txt'], dataset_path='ds.json').set_deposition(self.zen, deposition=1)
        self.assertEqual(ds.deposition.id, 1)

    def test_the_deposition_of_a_saved_dataset_does_not_change(self):
        self.dataset()
        with self.assertRaises(ValueError):
            LocalFiles(['a.txt']).save('ds.json')

    def test_a_new_version_stays_with_the_dataset(self):
        ds = self.dataset('a.txt')
        ds.upload(progress=False)
        ds.deposition.publish()
        ds.deposition.new_version()
        ds.add(['b.txt']).upload(progress=False)
        self.assertEqual([f.filename for f in ds.deposition.files], ['a.txt', 'b.txt'])
        ds = LocalFiles(['a.txt', 'b.txt'], dataset_path='ds.json').set_deposition(self.zen)
        self.assertEqual(ds.deposition.id, 2)

    def test_save_and_open(self):
        LocalFiles(['a.txt', 'b.txt'], template='{name}.txt').save('new/ds.json')
        with self.assertWarns(DeprecationWarning):
            ds = LocalFiles.from_file('new/ds.json')
        self.assertEqual(ds.filenames, ['a.txt', 'b.txt'])
        self.assertEqual(ds[1].properties, {'name': 'b'})
        self.assertEqual(ds.storage_size, 2 * len('content of a.txt'))
        self.assertEqual(ds.summary(), {'name_min': 'a', 'name_max': 'b'})
        self.assertEqual(ds.dataset_path, 'new/ds.json')

    def test_save_drops_the_files_that_left_the_dataset(self):
        names = [self.write(f'{i}.txt', str(i)) for i in range(4)]
        LocalFiles(names).save('ds.json')
        ds = LocalFiles(names[:1]).save('ds.json')
        self.assertEqual(ds.filenames, names[:1])

    def test_add_remove_and_filter(self):
        ds = LocalFiles(['a.txt']).add(['b.txt'])
        self.assertEqual(ds.filenames, ['a.txt', 'b.txt'])
        self.assertEqual(ds.filter(lambda file: 'b' in file.filename).filenames, ['b.txt'])
        self.assertEqual(ds.remove(0).filenames, ['b.txt'])
        with self.assertRaises(ValueError):
            ds.remove(1)
        with self.assertRaises(ValueError):
            LocalFiles(['a.txt', 'other/a.txt'])

    def test_template(self):
        ds = LocalFiles.from_template('http://example.com/{year}_{band}.tif')
        self.assertEqual(ds.placeholders, {'year', 'band'})
        for call in (ds.save, ds.upload, lambda: ds.add(['a.txt']), lambda: ds.modify_url('a')):
            with self.assertRaises(ValueError):
                call()
        ds.expand(year=[2000, 2001]).expand(band='red')
        self.assertEqual(ds.filenames, ['2000_red.tif', '2001_red.tif'])
        self.assertEqual(ds[0].properties, {'year': 2000, 'band': 'red'})
        ds.modify_url(prefix='x', suffix='?download=1')
        self.assertEqual(ds[1].url, 'xhttp://example.com/2001_red.tif?download=1')
        with self.assertRaises(ValueError):
            ds.expand(year=1)

    def test_expand_needs_lists_of_the_same_length(self):
        ds = LocalFiles.from_template('{a}{b}.txt')
        with self.assertRaises(ValueError):
            ds.expand(a=[1, 2], b=[1])


class TestMetadataOfADeposition(DepositTest):
    def test_the_metadata_is_the_one_of_the_deposition(self):
        dep = self.create()
        self.assertIsInstance(dep.metadata, Metadata)
        dep.metadata.keywords = ['one', 'two']
        dep.update()
        self.assertEqual(self.stored(dep)['metadata']['keywords'], ['one', 'two'])

    def test_reading_the_access_right_does_not_change_the_license_that_is_sent(self):
        dep = self.create(license='cc-by-nc-sa-4.0')
        self.assertEqual(dep.metadata.access_right.data, 'open')
        dep.update()
        self.assertEqual(self.stored(dep)['metadata']['license'], 'cc-by-nc-sa-4.0')

    def test_reading_the_access_right_gives_the_default_license_when_there_is_none(self):
        dep = self.create()
        self.assertEqual(dep.metadata.access_right.data, 'open')
        dep.update()
        self.assertEqual(self.stored(dep)['metadata']['license'], 'cc-by')

    def test_an_access_right_that_was_given_is_sent_as_it_is(self):
        dep = self.create(access_right='closed')
        self.assertEqual(dep.metadata.access_right.data, 'closed')
        dep.update()
        self.assertEqual(self.stored(dep)['metadata']['access_right'], 'closed')
        self.assertNotIn('license', self.stored(dep)['metadata'])


class TestAddressThatChanged(DepositTest):
    def test_a_file_at_another_address_is_sent(self):
        for change in ('modify_url', 'url'):
            with self.subTest(change=change):
                self.setUp()
                self.service.public.update({'v1.tif': b'old!', 'v2.tif': b'new!'})
                url = self.service.url + '/public/v1.tif'
                with patch('zen.dataset.read_headers', return_value={}):
                    ds = LocalFiles([{'filename': 'x.tif', 'links': {'download': url}}])
                    dep = self.create()
                    ds[0].upload(dep, progress=False)
                    if change == 'url':
                        ds[0].url = url.replace('v1', 'v2')
                    else:
                        ds.modify_url(lambda url: url.replace('v1', 'v2'))
                    ds[0].upload(dep, progress=False)
                self.assertEqual(self.stored(dep)['contents'], {'x.tif': b'new!'})

    def test_a_file_at_another_address_is_sent_after_a_save(self):
        def script(old, new):
            return self.dataset_at(LocalFiles([new], dataset_path='ds.json'))

        def modified(old, new):
            ds = LocalFiles.from_file('ds.json')
            return self.dataset_at(ds.modify_url(lambda url: url.replace(old, new)))

        for way in (script, modified):
            with self.subTest(way=way.__name__):
                self.setUp()
                self.service.public.update({'a.tif': b'old!', 'b.tif': b'new!'})
                old, new = (self.service.url + f'/public/{name}.tif' for name in 'ab')
                self.dataset_at(LocalFiles([self.named(old)], dataset_path='ds.json'))
                with patch('zen.dataset.read_headers', return_value={}):
                    way(old, self.named(new) if way is script else new)
                self.assertEqual(self.service.depositions[1]['contents'], {'x.tif': b'new!'})

    def test_an_address_that_comes_back_needs_no_download(self):
        self.service.public['a.tif'] = b'old!'
        short = self.service.url + '/public/'
        counts = []
        for content in (b'old!', b'old!', b'old!', b'new!!'):
            self.service.public['a.tif'] = content
            ds = LocalFiles(['a.tif'], dataset_path='ds.json')
            ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
            with open('a.tif', 'wb') as file:
                file.write(b'local')
            ds.save()
            ds.modify_url(prefix=short)
            ds.upload(progress=False)
            counts.append(len(self.service.sent('GET', '/public/a.tif')))
        self.assertEqual(counts[0], counts[2])
        self.assertGreater(counts[3], counts[2])
        self.assertEqual(self.service.depositions[1]['contents'], {'a.tif': b'new!!'})

    def headers(self, url):
        """The size, the date and the ETag of a content, as `self.told` says which are given."""
        content = self.service.public[url.rsplit('/', 1)[-1]]
        day = datetime(2024, 1, 1) + timedelta(days=int(content.split()[1]))
        values = {
            'Content-Length': str(len(content)),
            'Last-Modified': day.strftime('%a, %d %b %Y %H:%M:%S GMT'),
            'ETag': f'"{content.decode()}"',
        }
        return {name: values[name] for name in self.told}

    def test_the_content_of_the_present_address_is_always_sent(self):
        random = Random(7)
        kinds = (
            ('Content-Length', 'Last-Modified'),
            ('Last-Modified',),
            ('Content-Length', 'ETag'),
            ('Content-Length',),
            (),
        )
        for number in range(120):
            self.told = kinds[number % len(kinds)]
            path, version, steps = f'ds{number}.json', 0, []
            for name in 'ab':
                self.service.public[f'{name}.tif'] = f'{name} 0 '.encode()
            first = self.service.url + '/public/a.tif'
            dep = self.create()

            def start(path=path, dep=dep, first=first):
                ds = LocalFiles([self.named(first)], dataset_path=path)
                return ds.set_deposition(self.zen, deposition=dep)

            with patch('zen.dataset.read_headers', self.headers):
                ds = start()
                ds.save()
                for _ in range(12):
                    step = random.choice(
                        ['change', 'start', 'save', 'move', 'url', 'read', 'upload', 'upload']
                    )
                    steps.append(step)
                    to = self.service.url + f'/public/{random.choice("ab")}.tif'
                    if step == 'change':
                        version += 1
                        name = random.choice('ab')
                        self.service.public[f'{name}.tif'] = f'{name} {version} '.encode()
                    elif step == 'start':
                        ds = start()
                    elif step == 'save':
                        ds.save()
                    elif step == 'move':
                        ds.modify_url(lambda url, to=to: to)
                    elif step == 'url':
                        ds[0].url = to
                    elif step == 'read':
                        ds.update_metadata()
                    else:
                        ds.upload(progress=False)
                        wanted = self.service.public[ds[0].url.rsplit('/', 1)[-1]]
                        self.assertEqual(
                            self.stored(dep)['contents'], {'x.tif': wanted}, (self.told, steps)
                        )

    def test_a_changed_file_is_sent_when_its_size_and_date_were_read_before_the_save(self):
        self.told = ('Content-Length', 'Last-Modified')
        prefix = self.service.url + '/public/'
        for version in range(3):
            self.service.public['a.tif'] = f'a {version} '.encode()
            self.write('a.tif', 'local')
            ds = LocalFiles(['a.tif'], dataset_path='ds.json')
            ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
            with patch('zen.dataset.read_headers', self.headers):
                ds.save()
                ds.modify_url(prefix=prefix)
                ds.update_metadata()
                ds.save()
                ds.upload(progress=False)
            contents = self.service.depositions[1]['contents']
            self.assertEqual(contents, {'a.tif': f'a {version} '.encode()})

    def test_a_server_that_gives_no_date_is_read_again(self):
        self.service.public['a.tif'] = b'old!'
        url = self.service.url + '/public/a.tif'
        dep = self.create()
        for headers in ({}, {'Content-Length': '4'}):
            with (
                self.subTest(headers=headers),
                patch('zen.dataset.read_headers', return_value=headers),
            ):
                self.service.public['a.tif'] = b'old!'
                file = LocalFile(self.named(url))
                file.upload(dep, progress=False)
                self.service.public['a.tif'] = b'new!'
                file.upload(dep, progress=False)
                self.assertEqual(self.stored(dep)['contents'], {'x.tif': b'new!'})

    def test_an_etag_tells_if_the_file_changed(self):
        self.service.public['a.tif'] = b'old!'
        dep = self.create()
        file = LocalFile(self.named(self.service.url + '/public/a.tif'))
        downloads = []
        for tag in ('"v1"', '"v1"', '"v2"'):
            with patch('zen.dataset.read_headers', return_value={'ETag': tag}):
                file.upload(dep, progress=False)
            downloads.append(len(self.service.sent('GET', '/public/a.tif')))
        self.assertEqual(downloads, [1, 1, 2])

    def named(self, url):
        return {'filename': 'x.tif', 'links': {'download': url}}

    def dataset_at(self, ds):
        ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
        ds.save()
        ds.upload(progress=False)

    def test_the_size_of_a_file_that_is_not_known_counts_as_zero(self):
        ds = LocalFiles([self.named('a.txt')])
        self.assertEqual(ds.storage_size, 0)

    def test_the_same_address_keeps_the_checksum(self):
        file = LocalFile({'filename': 'a.txt', 'links': {'download': 'a.txt'}, 'checksum': 'abc'})
        file.url = 'a.txt'
        self.assertEqual(file.checksum, 'abc')


class TestThesis(DepositTest):
    def test_a_thesis_is_sent_with_the_name_that_the_vocabulary_has(self):
        fields = {**FIELDS, 'title': 'T', 'upload_type': 'publication'}
        metadata = {**fields, 'publication_type': 'thesis'}
        dep = self.zen.depositions.create(metadata)
        self.assertEqual(self.stored(dep)['metadata']['publication_type'], 'dissertation')
        dep.update({**metadata, 'title': 'Other'})
        self.assertEqual(self.stored(dep)['metadata']['publication_type'], 'dissertation')
        self.assertEqual(metadata['publication_type'], 'thesis')


class TestLostAnswer(DepositTest):
    def test_the_log_says_that_an_empty_deposition_can_be_on_the_service(self):
        self.service.failures.append(('POST', '/deposit/depositions', 'lost'))
        with self.assertLogs('zen', 'WARNING') as logs, self.assertRaises(Exception):  # noqa: B017
            self.create()
        self.assertIn('empty draft', logs.output[0])

    def test_nothing_is_said_when_the_request_was_not_sent(self):
        address = self.service.url
        self.service.close()
        with patch('zen.api.logger.warning') as warning, self.assertRaises(OSError):
            Zenodo(address, TOKEN).depositions.create({'title': 'A title', **FIELDS})
        warning.assert_not_called()


class TestAnswersThatAreNotJson(DepositTest):
    """Only an empty body is accepted as an answer with no JSON."""

    # Name: method and end of the path of the request, the call, and what the service holds when
    # it did the work
    operations = {
        'update': (
            'PUT',
            '/depositions/{id}',
            lambda dep: dep.update({'title': 'Other'}),
            lambda stored: stored['metadata']['title'] == 'Other',
        ),
        'publish': (
            'POST',
            '/actions/publish',
            lambda dep: dep.publish(),
            lambda stored: stored['submitted'],
        ),
        'edit': (
            'POST',
            '/actions/edit',
            lambda dep: dep.edit(),
            lambda stored: stored['state'] == 'inprogress',
        ),
        'discard': (
            'POST',
            '/actions/discard',
            lambda dep: dep.discard(),
            lambda stored: stored['state'] == 'done',
        ),
        'new_version': (
            'POST',
            '/actions/newversion',
            lambda dep: dep.new_version(),
            lambda stored: stored['latest_draft'] is not None,
        ),
    }

    def ready(self, name):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        if name in ('edit', 'discard', 'new_version'):
            dep.publish()
        if name == 'discard':
            dep.edit()
        return dep

    def test_a_page_of_html_is_an_error_and_the_work_is_not_taken_as_done(self):
        for name, (method, end, call, done) in self.operations.items():
            with self.subTest(name=name):
                dep = self.ready(name)
                self.service.failures = [(method, end.format(id=dep.id), 200)]
                with self.assertRaisesRegex(Exception, NOT_EXPECTED):
                    call(dep)
                self.assertFalse(done(self.stored(dep)))

    def test_an_answer_that_is_not_json_does_not_publish(self):
        dep = self.ready('publish')
        self.service.failures = [('POST', '/actions/publish', 200)]
        with self.assertRaisesRegex(Exception, NOT_EXPECTED):
            dep.publish()
        self.assertFalse(dep.is_published)

    def test_an_empty_answer_is_accepted(self):
        for name, (method, end, call, done) in self.operations.items():
            for status in (202, 204):
                with self.subTest(name=name, status=status):
                    dep = self.ready(name)
                    self.empty_answer(method, end.format(id=dep.id), status)
                    self.assertIs(call(dep), dep)
                    self.assertTrue(done(self.stored(dep)))

    def test_a_list_of_files_that_is_not_json_is_an_error(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        self.service.failures = [('GET', f'/depositions/{dep.id}/files', 200)]
        with self.assertRaisesRegex(Exception, NOT_EXPECTED):
            len(dep.files)

    def test_an_empty_list_of_files_is_accepted(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        self.empty_answer('GET', f'/depositions/{dep.id}/files', 200)
        len(dep.files)

    def test_an_empty_answer_to_a_delete_is_accepted(self):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        dep.files.delete(dep.files[0])
        self.assertEqual(self.stored(dep)['contents'], {})
        dep.delete()
        self.assertEqual(self.service.depositions, {})


class TestDownload(DepositTest):
    """`ZenodoFile.download()`: the file of a draft, and the file at another address."""

    modes = ('draft', 'public')

    def a_file(self, mode):
        dep = self.create()
        dep.files.create('a.txt', progress=False)
        file = dep.files[0]
        if mode == 'public':
            self.service.public['c.txt'] = b'content of a.txt'
            file['links']['download'] = self.service.url + '/public/c.txt'
        return dep, file

    def folder(self):
        return os.path.realpath(tempfile.mkdtemp(dir='.'))

    def read(self, path):
        with open(path, 'rb') as file:
            return file.read()

    def test_a_name_that_leaves_the_folder_is_saved_under_its_base_name(self):
        for mode in self.modes:
            for kind in ('up', 'absolute'):
                with self.subTest(mode=mode, kind=kind):
                    _, file = self.a_file(mode)
                    out, elsewhere = self.folder(), self.folder()
                    file['filename'] = '../out.tif' if kind == 'up' else f'{elsewhere}/x.tif'
                    base = 'out.tif' if kind == 'up' else 'x.tif'
                    path = file.download(out)
                    self.assertEqual(os.path.realpath(path), os.path.join(out, base))
                    self.assertEqual(self.read(path), b'content of a.txt')
                    self.assertEqual(os.listdir(elsewhere), [])
                    self.assertFalse(os.path.exists(os.path.join(os.path.dirname(out), base)))
                    self.assertEqual(os.listdir(out), [base])

    def test_a_name_with_a_folder_is_saved_inside_the_folder_given(self):
        for mode in self.modes:
            with self.subTest(mode=mode):
                _, file = self.a_file(mode)
                out = self.folder()
                file['filename'] = 'a/x.tif'
                path = file.download(out)
                self.assertTrue(os.path.realpath(path).startswith(out + os.sep), path)
                self.assertEqual(self.read(path), b'content of a.txt')

    def test_a_cut_download_leaves_no_partial_file(self):
        for mode, text in (('draft', '/deposit-files/'), ('public', '/public/')):
            with self.subTest(mode=mode):
                _, file = self.a_file(mode)
                out = self.folder()
                self.cut(text)
                with self.assertRaises(DOWNLOAD_ERRORS):
                    file.download(out)
                self.assertEqual(os.listdir(out), [])

    def test_a_cut_download_leaves_the_good_copy(self):
        for mode, text in (('draft', '/deposit-files/'), ('public', '/public/')):
            with self.subTest(mode=mode):
                _, file = self.a_file(mode)
                out = self.folder()
                good = os.path.join(out, 'a.txt')
                with open(good, 'wb') as copy:
                    copy.write(b'the good copy')
                self.cut(text)
                with self.assertRaises(DOWNLOAD_ERRORS):
                    file.download(out)
                self.assertEqual(os.listdir(out), ['a.txt'])
                self.assertEqual(self.read(good), b'the good copy')

    def test_a_download_with_another_checksum_is_refused_and_leaves_the_good_copy(self):
        for mode in self.modes:
            with self.subTest(mode=mode):
                dep, file = self.a_file(mode)
                self.assertIn('checksum', file)
                out = self.folder()
                good = os.path.join(out, 'a.txt')
                with open(good, 'wb') as copy:
                    copy.write(b'the good copy')
                self.service.public['c.txt'] = b'other bytes'
                self.stored(dep)['contents']['a.txt'] = b'other bytes'
                with self.assertRaises(DOWNLOAD_ERRORS):
                    file.download(out)
                self.assertEqual(os.listdir(out), ['a.txt'])
                self.assertEqual(self.read(good), b'the good copy')

    def test_a_download_with_another_checksum_leaves_no_file(self):
        for mode in self.modes:
            with self.subTest(mode=mode):
                dep, file = self.a_file(mode)
                out = self.folder()
                self.service.public['c.txt'] = b'other bytes'
                self.stored(dep)['contents']['a.txt'] = b'other bytes'
                with self.assertRaises(DOWNLOAD_ERRORS):
                    file.download(out)
                self.assertEqual(os.listdir(out), [])

    def test_a_file_with_no_checksum_is_saved(self):
        for mode in self.modes:
            with self.subTest(mode=mode):
                dep, file = self.a_file(mode)
                del file['checksum']
                out = self.folder()
                self.service.public['c.txt'] = b'other bytes'
                self.stored(dep)['contents']['a.txt'] = b'other bytes'
                self.assertEqual(self.read(file.download(out)), b'other bytes')

    def test_a_download_with_the_checksum_of_the_deposition_is_saved(self):
        for mode in self.modes:
            with self.subTest(mode=mode):
                _, file = self.a_file(mode)
                out = self.folder()
                path = file.download(out)
                self.assertEqual(path, os.path.join(out, 'a.txt'))
                self.assertEqual(self.read(path), b'content of a.txt')
                self.assertEqual(os.listdir(out), ['a.txt'])


class TestLocalFileUpdate(unittest.TestCase):
    def file(self, url, **fields):
        return LocalFile({'filename': 'a.tif', 'links': {'download': url}, **fields})

    def test_the_checksum_goes_when_the_url_changes_and_nothing_tells_the_same_content(self):
        cases = {
            'nothing known': ({}, {}),
            'only the first has size and date': (
                {'filesize': 10, 'filedate': '2024-01-02T03:04:05'},
                {},
            ),
        }
        for name, (old, new) in cases.items():
            with self.subTest(name):
                file = self.file('http://x/1/a.tif', checksum='abc', **old)
                file.update(self.file('http://x/2/a.tif', **new))
                self.assertIsNone(file.checksum)
                self.assertEqual(file.url, 'http://x/2/a.tif')

    def test_the_checksum_stays_when_the_url_is_the_same(self):
        file = self.file('http://x/1/a.tif', checksum='abc')
        file.update(self.file('http://x/1/a.tif'))
        self.assertEqual(file.checksum, 'abc')

    def test_the_checksum_stays_when_the_size_or_the_date_tell_the_same_content(self):
        date = '2024-01-02T03:04:05'
        cases = {
            'size and date': (
                {'filesize': 10, 'filedate': date},
                {'filesize': 10, 'filedate': date},
            ),
            'size': ({'filesize': 10}, {'filesize': 10}),
            'date': ({'filedate': date}, {'filedate': date}),
        }
        for name, (old, new) in cases.items():
            with self.subTest(name):
                file = self.file('http://x/1/a.tif', checksum='abc', **old)
                file.update(self.file('http://x/1/a.tif', **new))
                self.assertEqual(file.checksum, 'abc')
                # At another address, only both tell it
                file.update(self.file('http://x/2/a.tif', **new))
                self.assertEqual(file.checksum, 'abc' if len(new) == 2 else None)

    def test_a_checksum_comes_with_its_own_size_and_date(self):
        file = self.file('http://x/1/a.tif', checksum='abc', filesize=10, etag='"v1"')
        file.update(self.file('http://x/1/a.tif', checksum='def'))
        self.assertEqual((file.checksum, file.filesize, file.get('etag')), ('def', None, None))

    def test_a_date_that_was_not_known_does_not_tell_the_same_content(self):
        for key, value in (('filedate', '2024-01-02T03:04:05'), ('etag', '"v1"')):
            with self.subTest(key=key):
                file = self.file('http://x/1/a.tif', checksum='abc', filesize=10)
                file.update(self.file('http://x/1/a.tif', filesize=10, **{key: value}))
                self.assertIsNone(file.checksum)

    def test_the_checksum_comes_back_after_two_other_addresses(self):
        file = self.file('http://x/1/a.tif', checksum='abc', filesize=10)
        for number in (2, 3):
            file.url = f'http://x/{number}/a.tif'
            self.assertIsNone(file.checksum)
        file.url = 'http://x/1/a.tif'
        self.assertEqual((file.checksum, file.filesize), ('abc', 10))

    def test_the_checksum_goes_when_the_size_or_the_date_differ(self):
        cases = {
            'size': ({'filesize': 10}, {'filesize': 11}),
            'date': ({'filedate': '2024-01-02T03:04:05'}, {'filedate': '2024-01-02T03:04:06'}),
        }
        for url in ('http://x/1/a.tif', 'http://x/2/a.tif'):
            for name, (old, new) in cases.items():
                with self.subTest(name, url=url):
                    file = self.file('http://x/1/a.tif', checksum='abc', **old)
                    file.update(self.file(url, **new))
                    self.assertIsNone(file.checksum)

    def test_the_checksum_of_the_other_file_wins(self):
        file = self.file('http://x/1/a.tif', checksum='abc')
        file.update(self.file('http://x/2/a.tif', checksum='def'))
        self.assertEqual(file.checksum, 'def')

    def test_a_dataset_that_merges_a_file_at_another_url_forgets_the_checksum(self):
        ds = LocalFiles([self.file('http://x/1/a.tif', checksum='abc')])
        ds.merge(LocalFiles(['http://x/2/a.tif']))
        self.assertEqual(len(ds), 1)
        self.assertEqual(ds[0].url, 'http://x/2/a.tif')
        self.assertIsNone(ds[0].checksum)


class TestTemporaryFiles(DepositTest):
    """Two downloads at the same time do not share a file. The name sent does not change."""

    def two_services(self):
        other = FakeService()
        self.addCleanup(other.close)
        self.service.public['c.tif'] = b'first content'
        other.public['c.tif'] = b'second content, longer'
        return self.service.url + '/public/c.tif', other.url + '/public/c.tif'

    def together(self, deposit):
        """Runs `deposit(dep, url)` for two links with one base name, in two threads. Each
        waits, before it sends its file, for the other to have downloaded its own. Gives the
        files that were sent, with their content, and the errors."""
        urls = self.two_services()
        deps = [self.create(), self.create()]
        barrier = threading.Barrier(2, timeout=10)
        original = APIZenodo.create_deposition_file
        sent, errors = {}, []

        def create(api, deposition_id, filename, *args, **kwargs):
            barrier.wait()
            with open(filename, 'rb') as file:
                sent[deposition_id] = (filename, file.read())
            return original(api, deposition_id, filename, *args, **kwargs)

        def run(dep, url):
            try:
                deposit(dep, url)
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=run, args=pair) for pair in zip(deps, urls, strict=True)]
        with patch.object(APIZenodo, 'create_deposition_file', create):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        return deps, sent, errors

    def check(self, deps, sent, errors):
        self.assertEqual(errors, [])
        self.assertEqual(len(sent), 2)
        self.assertEqual(len({path for path, _ in sent.values()}), 2, sent)
        self.assertEqual(self.stored(deps[0])['contents'], {'c.tif': b'first content'})
        self.assertEqual(self.stored(deps[1])['contents'], {'c.tif': b'second content, longer'})
        self.assertEqual(os.listdir('.zen'), [])

    def test_two_files_created_at_the_same_time_do_not_share_a_file(self):
        deps, sent, errors = self.together(lambda dep, url: dep.files.create(url, progress=False))
        self.check(deps, sent, errors)

    def test_two_files_uploaded_at_the_same_time_do_not_share_a_file(self):
        deps, sent, errors = self.together(
            lambda dep, url: LocalFile(url).upload(dep, progress=False)
        )
        self.check(deps, sent, errors)

    def test_the_name_sent_is_the_one_of_the_file_at_the_address(self):
        self.service.public['c d.tif'] = b'remote'
        dep = self.create()
        dep.files.create(self.service.url + '/public/c%20d.tif?download=1', progress=False)
        LocalFile(self.service.url + '/public/c%20d.tif?x=1').upload(dep, progress=False)
        self.assertEqual(self.stored(dep)['contents'], {'c d.tif': b'remote'})
        self.assertEqual(os.listdir('.zen'), [])


if __name__ == '__main__':
    unittest.main()
