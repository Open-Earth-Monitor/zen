"""The old API, /api/deposit/depositions."""

import contextlib
import os
import socket
import tempfile
import traceback
import unittest
from unittest.mock import patch

from tests.fake_service import TOKEN, FakeService
from zen.api import APIResponseError, Zenodo
from zen.dataset import Deposition, LocalFile, LocalFiles
from zen.metadata import Dataset, Metadata

# What a publish needs, with the title
FIELDS = {
    'upload_type': 'dataset',
    'description': 'A description',
    'creators': [{'name': 'Silva, Ana'}],
}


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


if __name__ == '__main__':
    unittest.main()
