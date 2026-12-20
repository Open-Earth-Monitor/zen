import hashlib
import inspect
import os
import tempfile
import unittest
import warnings
from unittest.mock import patch

import zen
from tests.fake_service import NATIVE, TOKEN, FakeService
from zen import InvenioRDM, InvenioRDMError, Metadata, Zenodo
from zen.errors import UploadError
from zen.record import Draft


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        self.addCleanup(self.service.close)
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.dir = tempdir.name
        self.zen = Zenodo(self.service.url, TOKEN)
        sleep = patch('zen.record.sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        read_sleep = patch('zen.invenioRDM.sleep')
        self.read_sleep = read_sleep.start()
        self.addCleanup(read_sleep.stop)
        http_sleep = patch('zen.http.sleep')
        self.http_sleep = http_sleep.start()
        self.addCleanup(http_sleep.stop)

    def path(self, name, content=None):
        path = os.path.join(self.dir, name)
        if content is not None:
            with open(path, 'wb') as file:
                file.write(content)
        return path

    def draft(self):
        return self.zen.create_draft(quietly=True)

    def fill(self, draft=None):
        """A draft with the fields that a publish needs, not sent yet."""
        draft = draft or self.draft()
        draft.metadata.resource_type = 'dataset'
        draft.metadata.title = 'A title'
        draft.metadata.publication_date = '2024-01-01'
        draft.metadata.creators.add('Silva, Ana')
        return draft

    def ready(self, draft=None):
        """A draft with the fields and the file that a publish needs, sent to the service."""
        draft = self.fill(draft).update(quietly=True)
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        return draft


class TestDraft(ServiceTest):
    def test_the_token_of_the_client_reaches_the_draft(self):
        self.assertEqual(self.draft().files.keys(), [])

    def test_the_token_of_a_call_reaches_the_draft(self):
        draft = InvenioRDM(self.service.url).create_draft(token=TOKEN, quietly=True)
        self.assertEqual(draft.files.keys(), [])

    def test_the_native_format_is_asked_and_the_token_is_not_in_the_url(self):
        self.draft()
        request = self.service.requests[-1]
        self.assertTrue(request['headers']['Accept'].startswith(NATIVE))
        self.assertEqual(request['query'], '')

    def test_the_token_is_not_sent_to_another_host(self):
        other = FakeService()
        self.addCleanup(other.close)
        with self.assertRaises(InvenioRDMError):
            self.zen.http_get(other.url + '/api/records/r1')
        self.assertNotIn('Authorization', other.requests[0]['headers'])

    def test_the_authorization_header_in_any_case_is_not_sent_to_another_host(self):
        other = FakeService()
        self.addCleanup(other.close)
        for name in ('Authorization', 'authorization', 'AUTHORIZATION'):
            with self.subTest(name=name, where='client'):
                other.requests.clear()
                client = InvenioRDM(self.service.url, TOKEN, headers={name: 'Bearer secret'})
                with self.assertRaises(InvenioRDMError):
                    client.http_get(other.url + '/api/records/r1')
                self.assertNotIn('authorization', [k.lower() for k in other.requests[0]['headers']])
            with self.subTest(name=name, where='call'):
                other.requests.clear()
                with self.assertRaises(InvenioRDMError):
                    self.zen.http_get(
                        other.url + '/api/records/r1', headers={name: 'Bearer secret'}
                    )
                self.assertNotIn('authorization', [k.lower() for k in other.requests[0]['headers']])

    def test_the_authorization_header_in_any_case_is_sent_to_the_own_host(self):
        for name in ('Authorization', 'authorization', 'AUTHORIZATION'):
            with self.subTest(name=name):
                client = InvenioRDM(self.service.url, headers={name: f'Bearer {TOKEN}'})
                self.assertEqual(client.create_draft(quietly=True).files.keys(), [])

    def test_update_sends_the_metadata_and_keeps_the_doi(self):
        draft = self.fill(self.draft().reserve_doi(quietly=True)).update(quietly=True)
        draft.metadata['title'] = 'Other title'
        draft.update(quietly=True)
        again = self.zen.get_draft(draft.id)
        self.assertEqual(again.title, 'Other title')
        self.assertEqual(again.doi, f'10.5072/{draft.id}')
        self.assertEqual([error['field'] for error in draft.errors], ['files.enabled'])

    def test_a_license_can_be_sent_back(self):
        draft = self.fill()
        draft.metadata.update(
            title='A title', rights=[{'id': 'cc-by-nc-sa-4.0'}, {'title': {'en': 'My own license'}}]
        )
        draft.update(quietly=True)
        self.assertIn('icon', draft.metadata['rights'][0])
        draft.update(quietly=True)
        self.assertNotIn('metadata.rights.0.icon', [error['field'] for error in draft.errors])
        self.assertEqual(draft.metadata['rights'][1]['title'], {'en': 'My own license'})

    def test_update_warns_about_invalid_fields(self):
        draft = self.fill()
        del draft.metadata['title']
        with self.assertWarnsRegex(UserWarning, 'metadata.title: Missing data'):
            draft.update(quietly=True)
        self.assertEqual(draft.errors[0]['field'], 'metadata.title')

    def test_update_does_not_warn_about_files_not_sent_yet(self):
        draft = self.fill()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            draft.update(quietly=True)
        self.assertEqual(caught, [])
        self.assertEqual([error['field'] for error in draft.errors], ['files.enabled'])

    def test_edit_says_it_opens_the_record(self):
        draft = self.ready()
        draft.publish(quietly=True)
        with self.assertLogs('zen', 'INFO') as logs:
            edit = draft.edit()
        self.assertEqual(edit.id, draft.id)
        self.assertIn('opened to edit', logs.output[0])

    def test_publish_edit_and_new_version(self):
        draft = self.ready()
        self.assertFalse(draft.is_published)
        draft.publish(quietly=True)
        self.assertTrue(draft.is_published)
        self.assertFalse(draft.is_editing)
        record = self.zen.get_record(draft.id)
        version = record.new_version(quietly=True)
        self.assertNotEqual(version.id, record.id)
        self.assertEqual(version.concept_id, record.concept_id)
        self.assertTrue(record.edit(quietly=True).is_editing)

    def test_the_delete_of_an_edit_keeps_the_published_record(self):
        record = self.ready().publish(quietly=True)
        record.edit(quietly=True).delete(quietly=True)
        self.assertTrue(self.zen.get_record(record.id).is_published)
        with self.assertRaises(InvenioRDMError) as context:
            self.zen.get_draft(record.id)
        self.assertEqual(context.exception.status_code, 404)

    def test_delete(self):
        draft = self.draft()
        draft.delete(quietly=True)
        with self.assertRaises(InvenioRDMError) as context:
            self.zen.get_draft(draft.id)
        self.assertEqual(context.exception.status_code, 404)

    def test_load_or_create_draft_creates_once(self):
        path = self.path('draft.json')
        first = self.zen.load_or_create_draft(path, quietly=True)
        second = self.zen.load_or_create_draft(path, quietly=True)
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(self.service.records), 1)
        with open(path) as file:
            self.assertNotIn(TOKEN, file.read())

    def test_load_or_create_draft_does_not_replace_a_deleted_draft(self):
        path = self.path('draft.json')
        self.zen.load_or_create_draft(path, quietly=True).delete(quietly=True)
        with self.assertRaises(InvenioRDMError):
            self.zen.load_or_create_draft(path, quietly=True)
        self.assertEqual(len(self.service.records), 0)

    def test_load_or_create_draft_with_a_wrong_folder_creates_no_draft(self):
        with self.assertRaises(ValueError):
            self.zen.load_or_create_draft(self.path('missing/draft.json'), quietly=True)
        self.assertEqual(len(self.service.records), 0)

    def test_load_draft_refuses_a_draft_of_another_service(self):
        path = self.path('draft.json')
        self.zen.load_or_create_draft(path, quietly=True)
        with self.assertRaisesRegex(ValueError, 'is not from'):
            Zenodo(Zenodo.url, TOKEN).load_draft(path)


class TestPublisher(ServiceTest):
    def test_a_zenodo_draft_starts_with_the_publisher(self):
        self.assertEqual(self.draft().metadata.publisher, 'Zenodo')

    def test_another_service_has_none(self):
        draft = InvenioRDM(self.service.url, TOKEN).create_draft(quietly=True)
        self.assertIsNone(draft.metadata.publisher)

    def test_a_draft_without_publisher_is_not_published(self):
        draft = InvenioRDM(self.service.url, TOKEN).create_draft(quietly=True)
        with self.assertRaisesRegex(InvenioRDMError, 'publisher'):
            draft.publish(quietly=True)

    def sent_metadata(self, draft):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')  # The metadata is partial on purpose
            draft.update(quietly=True)
        return self.service.sent('PUT')[-1]['json']['metadata']

    def test_a_metadata_without_publisher_keeps_the_one_of_the_draft(self):
        draft = self.draft()
        meta = Metadata(title='A title')
        draft.metadata = meta
        self.assertEqual(draft.metadata.publisher, 'Zenodo')
        self.assertEqual(self.sent_metadata(draft)['publisher'], 'Zenodo')
        self.assertNotIn('publisher', meta)

    def test_a_dict_without_publisher_keeps_the_one_of_the_draft(self):
        draft = self.draft()
        draft.metadata = {'title': 'A title'}
        self.assertEqual(draft.metadata.publisher, 'Zenodo')
        self.assertEqual(self.sent_metadata(draft)['publisher'], 'Zenodo')

    def test_a_publisher_in_the_metadata_wins(self):
        for value in (
            Metadata(title='A title', publisher='OpenGeoHub'),
            {'title': 'A title', 'publisher': 'OpenGeoHub'},
        ):
            with self.subTest(type=type(value).__name__):
                draft = self.draft()
                draft.metadata = value
                self.assertEqual(self.sent_metadata(draft)['publisher'], 'OpenGeoHub')

    def test_the_publisher_can_be_removed_after_the_metadata_is_set(self):
        draft = self.draft()
        draft.metadata = Metadata(title='A title')
        draft.metadata.publisher = None
        self.assertNotIn('publisher', self.sent_metadata(draft))

    def test_a_draft_of_a_service_without_publisher_gets_none(self):
        draft = InvenioRDM(self.service.url, TOKEN).create_draft(quietly=True)
        draft.metadata = Metadata(title='A title')
        self.assertIsNone(draft.metadata.publisher)
        self.assertNotIn('publisher', self.sent_metadata(draft))

    def test_the_path_of_the_readme_publishes(self):
        draft = self.draft()
        draft.metadata = Metadata(
            resource_type='dataset',
            title='A title',
            publication_date='2024-01-01',
            creators=['Silva, Ana'],
        )
        draft.update(quietly=True)
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        draft.publish(quietly=True)
        record = self.zen.get_record(draft.id)
        self.assertTrue(record.is_published)
        self.assertEqual(record.metadata.publisher, 'Zenodo')


class TestNewVersionDate(ServiceTest):
    """The fake service follows the real one: a new version has no publication date."""

    def test_a_new_version_without_a_date_is_refused_at_publish_and_accepted_after_the_date(self):
        draft = self.ready()
        draft.publish(quietly=True)
        version = self.zen.get_record(draft.id).new_version(quietly=True)
        self.assertEqual(version.metadata.title, 'A title')
        self.assertNotIn('publication_date', version.metadata)
        self.assertNotIn('version', version.metadata)
        with self.assertWarnsRegex(UserWarning, 'metadata.publication_date: Missing data'):
            version.update(quietly=True)
        version.import_files(quietly=True)
        with self.assertRaisesRegex(InvenioRDMError, 'publication_date'):
            version.publish(quietly=True)
        version.metadata.publication_date = '2024-02-01'
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            version.update(quietly=True)
        self.assertEqual(caught, [])
        self.assertTrue(version.publish(quietly=True).is_published)
        self.assertEqual(self.zen.get_record(draft.id).metadata.publication_date, '2024-01-01')

    def test_a_new_version_keeps_the_custom_fields_of_the_record(self):
        draft = self.fill()
        draft.metadata.custom_fields.code_repository = 'https://example.com/r'
        draft.update(quietly=True)
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        draft.publish(quietly=True)
        version = self.zen.get_record(draft.id).new_version(quietly=True)
        self.assertEqual(version.metadata.custom_fields.code_repository, 'https://example.com/r')
        version.metadata.publication_date = '2024-02-01'
        version.metadata.custom_fields.code_repository = 'https://example.com/other'
        version.update(quietly=True)
        old = self.zen.get_record(draft.id)
        self.assertEqual(old.metadata.custom_fields.code_repository, 'https://example.com/r')

    def test_an_update_lists_each_missing_field_but_the_publisher(self):
        draft = self.draft()
        with self.assertWarns(UserWarning):
            draft.update(quietly=True)
        fields = [error['field'] for error in draft.errors]
        self.assertEqual(
            fields,
            [
                'metadata.resource_type',
                'metadata.title',
                'metadata.publication_date',
                'metadata.creators',
                'files.enabled',
            ],
        )

    def test_a_publish_names_each_missing_field(self):
        draft = self.draft()
        with self.assertRaises(InvenioRDMError) as caught:
            draft.publish(quietly=True)
        message = str(caught.exception)
        self.assertIn('A validation error occurred.', message)
        for field in ('resource_type', 'title', 'publication_date', 'creators'):
            self.assertIn(f'metadata.{field}', message)
        self.assertNotIn('metadata.publisher', message)

    def test_a_publish_without_files_is_refused(self):
        draft = self.fill().update(quietly=True)
        with self.assertRaisesRegex(InvenioRDMError, 'files.enabled.*Missing uploaded files'):
            draft.publish(quietly=True)


class TestPublicReads(ServiceTest):
    """What is published is read without a token; a draft is not."""

    def setUp(self):
        super().setUp()
        self.anyone = Zenodo(self.service.url)
        self.id = self.ready().publish(quietly=True).id

    def test_a_record_and_its_files(self):
        record = self.anyone.get_record(self.id)
        self.assertEqual(record.title, 'A title')
        self.assertEqual(record.files.keys(), ['a.csv'])
        path = record.files['a.csv'].download(self.path('copy.csv'))
        with open(path, 'rb') as file:
            self.assertEqual(file.read(), b'a')

    def test_the_search_gives_only_what_is_published(self):
        draft = self.ready()
        hits = self.anyone.search_records('a title')['hits']['hits']
        self.assertEqual([hit['id'] for hit in hits], [self.id])
        self.assertIn('/uploads/', draft.links['self_html'])

    def test_a_draft_needs_the_token(self):
        draft = self.ready()
        for read in (self.anyone.get_draft, self.anyone.get_record, self.anyone.list_draft_files):
            with self.subTest(read=read.__name__), self.assertRaises(InvenioRDMError) as caught:
                read(draft.id)
            self.assertEqual(caught.exception.status_code, 403)


class TestUploadFile(ServiceTest):
    content = os.urandom(3 * 1024 * 1024 + 17)

    def setUp(self):
        super().setUp()
        self.file = self.path('data.zip', self.content)
        self.new = self.draft()

    def upload(self, **kwargs):
        return self.new.upload_file(self.file, quietly=True, **kwargs)

    def contents_sent(self):
        return len(self.service.sent('PUT', '/content'))

    def test_upload(self):
        file = self.upload()
        self.assertEqual((file.key, file.status), ('data.zip', 'completed'))
        self.assertEqual(file.size, len(self.content))
        self.assertEqual(self.new.files.keys(), ['data.zip'])
        headers = self.service.sent('PUT', '/content')[0]['headers']
        self.assertEqual(headers['Content-Length'], str(len(self.content)))
        self.assertNotIn('Transfer-Encoding', headers)

    def test_an_empty_file(self):
        self.file = self.path('empty.txt', b'')
        self.assertEqual(self.upload().size, 0)

    def test_the_same_file_is_not_sent_again(self):
        self.upload()
        self.upload()
        self.assertEqual(self.contents_sent(), 1)

    def test_a_changed_file_is_replaced(self):
        self.upload()
        self.path('data.zip', b'other content')
        self.assertEqual(self.upload().size, 13)
        self.assertEqual(len(self.new.files), 1)

    def test_transient_failures_are_tried_again(self):
        for failure in (
            ('PUT', '/content', 504),
            ('PUT', '/content', 'drop'),
            ('PUT', '/content', 'corrupt'),
            ('POST', '/commit', 502),
            ('POST', '/files', 'lost'),
            ('GET', '/files', 503),
        ):
            with self.subTest(failure=failure):
                self.new = self.draft()
                self.service.failures = [failure]
                self.assertEqual(self.upload().status, 'completed')
                self.assertEqual(self.service.failures, [])
                self.assertEqual(len(self.new.files), 1)

    def test_a_commit_with_a_lost_answer_does_not_send_the_file_again(self):
        self.service.failures = [('POST', '/commit', 'lost')]
        self.upload()
        self.assertEqual(self.contents_sent(), 1)

    def test_a_refused_upload_is_not_tried_again(self):
        self.service.failures = [('PUT', '/content', 403)]
        with self.assertRaises(InvenioRDMError):
            self.upload()
        self.sleep.assert_not_called()

    def test_max_retries(self):
        self.service.failures = [('PUT', '/content', 'corrupt')] * 3
        with self.assertRaises(UploadError):
            self.upload(max_retries=3)
        self.assertEqual(self.contents_sent(), 3)

    def test_a_missing_file(self):
        with self.assertRaises(ValueError):
            self.new.upload_file(self.path('missing.zip'))

    def changing(self, *contents, keep_date=False):
        """Each call of `DraftFile.upload` first writes the next content in the file."""
        original, pending = zen.record.DraftFile.upload, list(contents)
        before = os.stat(self.file)

        def upload(file, filename, quietly=False):
            if pending:
                self.path('data.zip', pending.pop(0))
                if keep_date:
                    os.utime(self.file, ns=(before.st_atime_ns, before.st_mtime_ns))
            return original(file, filename, quietly)

        return patch('zen.record.DraftFile.upload', upload)

    def in_the_draft(self):
        file = self.zen.get_draft(self.new.id).files['data.zip']
        return file.size, file.checksum, file.status

    def ends_with(self, content):
        md5 = hashlib.md5(content).hexdigest()
        self.assertEqual(self.in_the_draft(), (len(content), f'md5:{md5}', 'completed'))

    def test_a_file_that_changes_in_size_during_the_first_try_ends_in_the_draft(self):
        with self.changing(b'a shorter content'):
            self.upload()
        self.ends_with(b'a shorter content')

    def test_a_file_that_changes_with_the_same_size_and_date_ends_in_the_draft(self):
        other = os.urandom(len(self.content))
        with self.changing(other, keep_date=True):
            self.upload()
        self.ends_with(other)

    def test_a_file_that_changes_in_a_try_that_fails_for_another_reason_ends_in_the_draft(self):
        self.service.failures = [('PUT', '/content', 504)]
        with self.changing(b'changed before the PUT'):
            self.upload()
        self.ends_with(b'changed before the PUT')
        # The size and the date are compared after the failure, so the second try already expects
        # the new content
        self.assertEqual(self.contents_sent(), 2)
        self.assertEqual(self.sleep.call_count, 1)  # Only the try with the 504 failed

    def test_a_change_of_the_file_is_warned_in_the_log_unless_quietly(self):
        with self.changing(b'a shorter content'), self.assertLogs('zen', 'WARNING') as logs:
            self.new.upload_file(self.file)
        self.assertIn('changed during the upload', '\n'.join(logs.output))
        self.path('data.zip', self.content)
        self.new = self.draft()
        with self.changing(b'another content'), self.assertNoLogs('zen', 'WARNING'):
            self.upload()

    def test_a_file_that_changes_in_each_try_stops_and_says_so(self):
        original, sizes = zen.record.DraftFile.upload, iter(range(100, 200))

        def upload(file, filename, quietly=False):
            # Still being written: it changes before and after its content is read
            self.path('data.zip', os.urandom(next(sizes)))
            original(file, filename, quietly)
            self.path('data.zip', os.urandom(next(sizes)))
            return file

        with patch('zen.record.DraftFile.upload', upload):
            with self.assertRaises(UploadError) as caught:
                self.upload(max_retries=3)
        self.assertIn('3 tries', str(caught.exception))
        self.assertRegex(str(caught.exception), 'chang(ed|ing)')

    def test_a_file_that_does_not_change_is_read_once_for_its_checksum(self):
        self.service.failures = [('PUT', '/content', 504)] * 3
        with patch('zen.record.checksum', wraps=zen.record.checksum) as read:
            self.assertEqual(self.upload().status, 'completed')
        self.assertEqual(read.call_count, 1)

    def test_a_file_at_a_url_is_downloaded_and_sent(self):
        self.service.public['remote.zip'] = b'a remote file'
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir)
        file = self.new.upload_file(self.service.url + '/public/remote.zip', quietly=True)
        self.assertEqual((file.key, file.size, file.status), ('remote.zip', 13, 'completed'))
        self.assertEqual(os.listdir('.zen'), [])

    def lasting(self, *seconds):
        """Each try lasts the given seconds, by the clock of the upload."""
        times = []
        for number, length in enumerate(seconds):
            times += [number * 1000, number * 1000 + length]
        return patch('zen.record.monotonic', side_effect=times)

    def test_the_last_failure_tells_the_file_the_draft_and_what_to_do(self):
        self.service.failures = [('PUT', '/content', 500)] * 3
        with self.lasting(5, 40, 12), self.assertRaises(UploadError) as caught:
            self.upload(max_retries=3)
        message = str(caught.exception)
        for text in ('data.zip', f'draft {self.new.id}', '3 tries', '500', 'Nothing was published'):
            self.assertIn(text, message)
        self.assertIsInstance(caught.exception.error, InvenioRDMError)
        self.assertNotIn('..', message)

    def test_tries_cut_after_the_same_time_stop_early(self):
        self.service.failures = [('PUT', '/content', 500)] * 15
        with self.lasting(30, 31, 30), self.assertRaises(UploadError) as caught:
            self.upload()
        self.assertEqual(self.contents_sent(), 3)
        self.assertIn('each try stopped after about 30 s', str(caught.exception))
        self.assertIn('limits how long a request may take', str(caught.exception))

    def test_tries_of_other_lengths_go_on(self):
        self.service.failures = [('PUT', '/content', 500)] * 3
        with self.lasting(30, 5, 30, 1):
            self.assertEqual(self.upload().status, 'completed')

    def test_the_messages_go_to_the_zen_logger(self):
        self.service.failures = [('PUT', '/content', 500)]
        with self.assertLogs('zen', 'INFO') as logs:
            self.new.upload_file(self.file)
        text = '\n'.join(logs.output)
        self.assertIn("WARNING:zen:'data.zip', try 1 of 15, failed after", text)
        self.assertIn("INFO:zen:File 'data.zip' uploaded.", text)


class TestReads(ServiceTest):
    def setUp(self):
        super().setUp()
        self.id = self.draft().id

    def reads(self):
        return len(self.service.sent('GET', f'/api/records/{self.id}/draft'))

    def test_a_read_is_tried_again_after_a_server_failure(self):
        for failure in (503, 504, 'drop', 'lost'):
            with self.subTest(failure=failure):
                self.service.requests.clear()
                self.service.failures = [('GET', f'/records/{self.id}/draft', failure)]
                self.assertEqual(self.zen.get_draft(self.id).id, self.id)
                self.assertEqual(self.reads(), 2)

    def test_a_refused_read_is_not_tried_again(self):
        self.service.failures = [('GET', f'/records/{self.id}/draft', 403)]
        with self.assertRaises(InvenioRDMError):
            self.zen.get_draft(self.id)
        self.assertEqual(self.reads(), 1)
        self.read_sleep.assert_not_called()

    def test_a_read_gives_up_after_five_tries(self):
        self.service.failures = [('GET', f'/records/{self.id}/draft', 503)] * 6
        with self.assertRaises(InvenioRDMError):
            self.zen.get_draft(self.id)
        self.assertEqual(self.reads(), 5)
        self.assertEqual([call.args[0] for call in self.read_sleep.call_args_list], [1, 2, 4, 8])

    def test_a_write_is_not_tried_again(self):
        self.service.requests.clear()
        self.service.failures = [('POST', '/records', 503)]
        with self.assertRaises(InvenioRDMError):
            self.draft()
        self.assertEqual(len(self.service.sent('POST', '/records')), 1)


class TestFileNames(ServiceTest):
    name = 'Esp\u00edrito-Santo.xlsx'  # composed, as typed
    stored = 'Espi\u0301rito-Santo.xlsx'  # decomposed, as Zenodo may keep it

    def test_a_name_is_found_in_either_form(self):
        draft = self.draft()
        draft.upload_file(self.path('a.xlsx', b'data'), key=self.stored, quietly=True)
        draft.refresh_files()
        self.assertIn(self.name, draft.files)
        self.assertEqual(draft.files[self.name].key, self.stored)

    def test_the_same_file_under_the_other_form_is_not_sent_again(self):
        draft = self.draft()
        file = self.path('a.xlsx', b'data')
        draft.upload_file(file, key=self.stored, quietly=True)
        draft.upload_file(file, key=self.name, quietly=True)
        self.assertEqual(len(self.service.sent('PUT', '/content')), 1)


class TestImportFiles(ServiceTest):
    def test_a_new_version_gets_the_files_of_the_one_before(self):
        draft = self.ready()
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        draft.upload_file(self.path('b.csv', b'b'), quietly=True)
        draft.publish(quietly=True)
        version = self.zen.get_record(draft.id).new_version(quietly=True)
        self.assertEqual(len(version.files), 0)
        version.import_files(quietly=True)
        self.assertEqual(sorted(version.files.keys()), ['a.csv', 'b.csv'])
        version.upload_file(self.path('b.csv', b'B'), quietly=True)
        version.upload_file(self.path('a.csv', b'a'), quietly=True)
        self.assertEqual(len(self.service.sent('PUT', '/content')), 3)

    def test_a_draft_that_is_not_a_new_version_cannot_import(self):
        with self.assertRaises(InvenioRDMError):
            self.draft().import_files(quietly=True)


class TestFunctions(ServiceTest):
    """The functions and the methods are two forms of the same thing."""

    def test_the_functions_do_what_the_methods_do(self):
        url, path = self.service.url, self.path('draft.json')
        draft = zen.load_or_create_draft(path, TOKEN, url, quietly=True)
        self.assertEqual(zen.load_draft(path, TOKEN, url, quietly=True).id, draft.id)
        self.assertEqual(zen.get_draft(draft.id, TOKEN, url).id, draft.id)
        self.assertIsInstance(zen.create_draft(TOKEN, url, quietly=True), zen.Draft)
        self.assertEqual(zen.list_drafts(TOKEN, url)['hits']['total'], 2)
        self.assertIsInstance(zen.get_record(draft.id, url, TOKEN), zen.Record)

    def test_the_functions_with_a_token_need_the_service(self):
        with patch('requests.request') as request:
            for name, args in (
                ('list_drafts', []),
                ('create_draft', []),
                ('get_draft', ['r1']),
                ('load_draft', ['draft.json']),
                ('load_or_create_draft', ['draft.json']),
            ):
                with self.subTest(name=name), self.assertRaisesRegex(TypeError, 'base_url'):
                    getattr(zen, name)(*args, TOKEN)
            request.assert_not_called()

    def test_the_public_functions_read_from_zenodo(self):
        for name in ('get_record', 'search_records'):
            parameters = inspect.signature(getattr(zen, name)).parameters
            self.assertEqual(parameters['base_url'].default, Zenodo.url, name)


class InWorkFolder(ServiceTest):
    """The tests run in an empty folder: files that zen writes with no folder go there."""

    def setUp(self):
        super().setUp()
        self.work = os.path.join(self.dir, 'work')
        os.mkdir(self.work)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)

    def left(self, folder):
        """The names in a folder, but `.zen`, which must be empty."""
        names = sorted(os.listdir(folder))
        if '.zen' in names:
            self.assertEqual(os.listdir(os.path.join(folder, '.zen')), [])
            names.remove('.zen')
        return names


class TestUploadFromUrl(InWorkFolder):
    def sizes(self, draft):
        return {file.key: file.size for file in self.zen.get_draft(draft.id).files}

    def test_the_links_of_two_files_of_a_record_are_two_files(self):
        self.service.add_record('rec1', {'title': 'T'}, {'a.tif': b'aaa', 'b.tif': b'bbbb'})
        draft = self.draft()
        for name in ('a.tif', 'b.tif'):
            draft.upload_file(
                f'{self.service.url}/api/records/rec1/files/{name}/content', quietly=True
            )
        self.assertEqual(self.sizes(draft), {'a.tif': 3, 'b.tif': 4})
        self.assertEqual(self.left(self.work), [])

    def test_the_name_of_a_url_is_decoded_and_has_no_query(self):
        self.service.public['c d.tif'] = b'c d'
        draft = self.draft()
        draft.upload_file(self.service.url + '/public/c%20d.tif?download=1', quietly=True)
        self.assertEqual(self.sizes(draft), {'c d.tif': 3})

    def test_a_given_key_wins_over_the_name_of_the_url(self):
        self.service.public['one.bin'] = b'one'
        draft = self.draft()
        draft.upload_file(self.service.url + '/public/one.bin', key='other.bin', quietly=True)
        self.assertEqual(self.sizes(draft), {'other.bin': 3})

    def test_two_uploads_at_the_same_time_do_not_share_a_file(self):
        self.service.public['one.bin'] = b'first'
        self.service.public['two.bin'] = b'second!'
        first, second = self.draft(), self.draft()
        original, busy = zen.record.DraftFile.upload, []

        def upload(file, filename, quietly=False):
            if not busy:  # While the first file is on its way, the other upload runs
                busy.append(True)
                second.upload_file(self.service.url + '/public/two.bin', key='x.bin', quietly=True)
            return original(file, filename, quietly)

        with patch('zen.record.DraftFile.upload', upload):
            first.upload_file(self.service.url + '/public/one.bin', key='x.bin', quietly=True)
        self.assertEqual(self.sizes(first), {'x.bin': 5})
        self.assertEqual(self.sizes(second), {'x.bin': 7})
        self.assertEqual(self.left(self.work), [])


class TestDownload(InWorkFolder):
    content = b'good content'

    def setUp(self):
        super().setUp()
        self.service.add_record('rec1', {'title': 'T'}, {'a.csv': self.content})
        self.file = self.zen.get_record('rec1').files['a.csv']

    def serve(self, content):
        """The service gives other bytes than the ones that its record tells."""
        entry, (md5, size, _) = self.service.files['rec1']['a.csv']
        self.service.files['rec1']['a.csv'] = (entry, (md5, size, content))

    def read(self, path):
        with open(path, 'rb') as file:
            return file.read()

    def test_a_download_gives_the_content(self):
        path = self.file.download('copy.csv')
        self.assertEqual(self.read(path), self.content)
        self.assertEqual(self.left(self.work), ['copy.csv'])

    def test_a_download_with_no_name_uses_the_name_of_the_file(self):
        self.assertEqual(self.read(self.file.download()), self.content)
        self.assertEqual(self.left(self.work), ['a.csv'])

    def test_a_folder_that_another_download_made_meanwhile_is_used(self):
        mkdir = os.mkdir

        def meanwhile(path, *args):
            mkdir(path)
            mkdir(path, *args)

        with patch('zen.record.os.mkdir', meanwhile):
            made = zen.record._make_folders(os.path.join('a', 'b'))
        self.assertTrue(os.path.isdir('a/b'))
        self.assertEqual(made, [])

    def test_a_download_writes_nothing_else_in_the_current_directory(self):
        self.file.download()
        self.assertEqual(os.listdir(), ['a.csv'])

    def test_the_content_is_asked_with_no_encoding(self):
        self.file.download('copy.csv')
        request = self.service.sent('GET', '/files/a.csv/content')[-1]
        self.assertEqual(request['headers'].get('Accept-Encoding'), 'identity')

    def test_a_file_of_a_draft_is_downloaded(self):
        draft = self.draft()
        file = draft.upload_file(self.path('d.csv', b'draft content'), quietly=True)
        self.assertEqual(self.read(file.download('d.csv')), b'draft content')

    def test_other_bytes_than_the_record_tells_are_refused(self):
        for other in (b'bad content!', b'good c0ntent', b'short', b'a much longer content'):
            with self.subTest(content=other):
                self.serve(other)
                with self.assertRaises(UploadError) as caught:
                    self.file.download('copy.csv')
                self.assertIn('a.csv', str(caught.exception))
                self.assertEqual(self.left(self.work), [])

    def test_a_good_copy_stays_when_the_new_download_is_refused(self):
        with open('copy.csv', 'wb') as file:
            file.write(b'the good copy')
        self.serve(b'bad content!')
        with self.assertRaises(UploadError):
            self.file.download('copy.csv')
        self.assertEqual(self.read('copy.csv'), b'the good copy')
        self.assertEqual(self.left(self.work), ['copy.csv'])

    def test_a_good_copy_is_replaced_by_the_new_one(self):
        with open('copy.csv', 'wb') as file:
            file.write(b'an old copy')
        self.assertEqual(self.read(self.file.download('copy.csv')), self.content)
        self.assertEqual(self.left(self.work), ['copy.csv'])

    def entry(self, key):
        """A file whose key has a folder: the fake service has no such keys, so it is built."""
        content = b'tif data'
        self.service.public['x.tif'] = content
        data = {
            'key': key,
            'size': len(content),
            'checksum': 'md5:' + hashlib.md5(content).hexdigest(),
            'links': {'content': self.service.url + '/public/x.tif'},
        }
        return zen.record.RecordFile(data, self.zen)

    def test_a_name_with_a_folder_is_saved_in_that_folder(self):
        path = self.entry('a/x.tif').download()
        self.assertTrue(os.path.samefile(path, os.path.join(self.work, 'a', 'x.tif')))
        self.assertEqual(self.read(os.path.join(self.work, 'a', 'x.tif')), b'tif data')
        self.assertEqual(self.left(self.work), ['a'])

    def test_two_names_with_a_folder_do_not_meet(self):
        self.entry('a/x.tif').download()
        self.entry('b/x.tif').download()
        self.assertEqual(self.left(self.work), ['a', 'b'])

    def test_a_name_that_goes_out_of_the_folder_is_saved_in_it(self):
        outside = os.path.join(self.dir, 'outside')
        os.mkdir(outside)
        for key in ('../out.tif', 'a/../../out.tif', os.path.join(outside, 'out.tif')):
            with self.subTest(key=key):
                path = self.entry(key).download()
                self.assertTrue(os.path.samefile(path, os.path.join(self.work, 'out.tif')))
                self.assertEqual(self.read('out.tif'), b'tif data')
                self.assertEqual(os.listdir(outside), [])
                self.assertFalse(os.path.exists(os.path.join(self.dir, 'out.tif')))
                os.remove('out.tif')

    def test_a_given_filename_is_where_it_is_saved(self):
        target = os.path.join(self.dir, 'elsewhere.tif')
        self.entry('a/x.tif').download(target)
        self.assertEqual(self.read(target), b'tif data')
        self.assertEqual(self.left(self.work), [])


class TestReserveDoi(ServiceTest):
    def test_the_changes_not_sent_stay(self):
        draft = self.fill()
        draft.metadata.custom_fields.code_repository = 'https://example.com/r'
        draft.access['record'] = 'restricted'
        draft.reserve_doi(quietly=True)
        self.assertEqual(draft.doi, f'10.5072/{draft.id}')
        self.assertEqual(draft.metadata.title, 'A title')
        self.assertEqual(draft.metadata.creators, [zen.Person('Silva, Ana')])
        self.assertEqual(draft.metadata.custom_fields.code_repository, 'https://example.com/r')
        self.assertEqual(draft.access['record'], 'restricted')
        draft.update(quietly=True)
        stored = self.service.records[draft.id]
        self.assertEqual(stored['metadata']['title'], 'A title')
        self.assertEqual(stored['access']['record'], 'restricted')
        self.assertEqual(stored['pids']['doi']['identifier'], f'10.5072/{draft.id}')

    def test_the_links_and_the_doi_come_from_the_service(self):
        draft = self.draft()
        self.assertIsNone(draft.doi)
        draft.reserve_doi(quietly=True)
        self.assertEqual(draft.doi, f'10.5072/{draft.id}')
        self.assertIn('publish', draft.links)

    def test_a_reserved_doi_is_not_reserved_again(self):
        draft = self.draft().reserve_doi(quietly=True)
        draft.reserve_doi(quietly=True)
        self.assertEqual(len(self.service.sent('POST', '/pids/doi')), 1)


class TestLostAnswer(ServiceTest):
    def test_the_log_says_that_an_empty_draft_can_be_on_the_service(self):
        self.service.failures.append(('POST', '/api/records', 'lost'))
        with self.assertLogs('zen', 'WARNING') as logs:
            with self.assertRaises(zen.http.connection_errors):
                self.zen.create_draft(quietly=True)
        self.assertIn('empty draft', logs.output[0])
        self.assertEqual(len(self.service.records), 1)

    def test_the_log_says_it_also_when_a_proxy_gives_no_answer_of_the_service(self):
        self.service.failures.append(('POST', '/api/records', 504))
        with self.assertLogs('zen', 'WARNING') as logs, self.assertRaises(InvenioRDMError):
            self.zen.create_draft(quietly=True)
        self.assertIn('empty draft', logs.output[0])

    def test_nothing_is_said_when_the_request_was_not_sent(self):
        address = self.service.url
        self.service.close()
        with patch('zen.invenioRDM.logger.warning') as warning, self.assertRaises(OSError):
            InvenioRDM(address, TOKEN).create_draft(quietly=True)
        warning.assert_not_called()

    def test_a_draft_that_the_service_refuses_gives_no_such_message(self):
        self.service.failures.append(('POST', '/api/records', 403))
        with patch('zen.invenioRDM.logger.warning') as warning, self.assertRaises(InvenioRDMError):
            self.zen.create_draft(quietly=True)
        warning.assert_not_called()


class TestTimeouts(ServiceTest):
    def test_the_message_tells_that_nothing_moved_when_the_time_of_zen_ended(self):
        draft = self.draft()
        for error, text in (
            ('The write operation timed out', 'with nothing moving'),
            ('Connection reset by peer', 'limits how long a request may take'),
        ):
            with self.subTest(error=error):
                message = draft._not_sent('a.tif', 10, [600.0] * 3, error, 600.0)
                self.assertIn(text, message)
                self.assertIn('600 s', message)

    def test_the_content_of_a_file_has_as_long_to_be_sent(self):
        with patch('zen.http.requests.request', wraps=zen.http.requests.request) as request:
            self.ready().upload_file(self.path('a.csv', b'a'), quietly=True)
        times = {True: set(), False: set()}
        for call in request.call_args_list:
            times[call.kwargs.get('data') is not None].add(call.kwargs['timeout'])
        self.assertEqual(times, {True: {(600, 900)}, False: {(60, 900)}})


class TestUpdateFiles(ServiceTest):
    def sent_files(self):
        return self.service.sent('PUT')[-1]['json']['files']

    def test_the_preview_and_the_order_that_the_service_gave_are_sent_back(self):
        draft = self.ready()
        self.service.records[draft.id]['files'] = {
            'enabled': True,
            'default_preview': 'a.csv',
            'order': ['a.csv'],
        }
        draft.refresh()
        draft.update(quietly=True)
        self.assertEqual(
            self.sent_files(), {'enabled': True, 'default_preview': 'a.csv', 'order': ['a.csv']}
        )

    def test_the_preview_of_the_version_before_is_sent_after_the_import(self):
        route = self.service.route

        def with_preview(method, path, *args):
            status, data = route(method, path, *args)
            if method == 'GET' and path.endswith('/draft/files'):
                data = {**data, 'default_preview': 'a.csv', 'order': ['a.csv']}
            return status, data

        draft = self.ready()
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        version = draft.publish(quietly=True).new_version(quietly=True)
        self.service.route = with_preview
        version.import_files(quietly=True)
        version.metadata.publication_date = '2030-01-01'
        version.update(quietly=True)
        self.assertEqual(
            self.sent_files(), {'enabled': True, 'default_preview': 'a.csv', 'order': ['a.csv']}
        )

    def test_a_preview_deleted_from_the_draft_is_not_sent(self):
        draft = self.ready()
        draft.upload_file(self.path('p.csv', b'p'), quietly=True)
        self.service.records[draft.id]['files'] = {'enabled': True, 'default_preview': 'p.csv'}
        draft.refresh()
        draft.files['p.csv'].delete(quietly=True)
        draft.update(quietly=True)
        self.assertEqual(self.sent_files(), {'enabled': True})

    def test_a_preview_with_accents_is_found_in_either_unicode_form(self):
        composed, apart = 'p\u00e9.csv', 'pe\u0301.csv'
        draft = self.ready()
        draft.upload_file(self.path('p.csv', b'p'), apart, quietly=True)
        self.service.records[draft.id]['files'] = {
            'enabled': True,
            'default_preview': composed,
            'order': [composed],
        }
        draft.refresh()
        draft.refresh_files()
        draft.update(quietly=True)
        self.assertEqual(
            self.sent_files(), {'enabled': True, 'default_preview': apart, 'order': [apart]}
        )

    def test_a_preview_that_left_the_files_is_not_sent(self):
        draft = self.ready()
        draft.upload_file(self.path('b.csv', b'b'), quietly=True)
        self.service.records[draft.id]['files'] = {
            'enabled': True,
            'default_preview': 'gone.csv',
            'order': ['gone.csv', 'b.csv'],
        }
        draft.refresh()
        draft.refresh_files()
        draft.update(quietly=True)
        self.assertEqual(self.sent_files(), {'enabled': True, 'order': ['b.csv']})

    def test_a_draft_with_no_preview_and_no_order_sends_only_enabled(self):
        draft = self.ready()
        draft.update(quietly=True)
        self.assertEqual(self.sent_files(), {'enabled': True})


class TestPublishWithChanges(ServiceTest):
    def published(self, draft):
        return self.service.sent('POST', '/actions/publish')

    def test_a_service_that_gives_no_custom_fields_and_no_access_is_not_a_change(self):
        id = self.ready().id
        self.zen.get_draft(id).upload_file(self.path('a.csv', b'a'), quietly=True)
        data = self.zen.get_draft(id).data
        for field in ('custom_fields', 'access'):
            data.pop(field, None)
        draft = Draft(data, self.zen)
        self.assertIsNotNone(draft.title)
        self.assertEqual(draft.access, {})
        self.assertTrue(draft.publish(quietly=True).is_published)

    def test_changes_not_sent_stop_the_publish(self):
        draft = self.fill()
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        with self.assertRaisesRegex(ValueError, 'update.*refresh'):
            draft.publish(quietly=True)
        self.assertEqual(self.published(draft), [])
        self.assertFalse(self.service.records[draft.id]['is_published'])

    def test_a_change_after_the_update_stops_the_publish(self):
        changes = {
            'a field': lambda draft: draft.metadata.__setitem__('title', 'Another title'),
            'a property': lambda draft: setattr(draft.metadata, 'version', 'v2'),
            'a list': lambda draft: draft.metadata.creators.add('Costa, Bia'),
            'a custom field': lambda draft: setattr(
                draft.metadata.custom_fields, 'code_repository', 'https://example.com/r'
            ),
            'the access': lambda draft: draft.access.__setitem__('record', 'restricted'),
            'the files access': lambda draft: draft.access.__setitem__('files', 'restricted'),
            'a removed field': lambda draft: draft.metadata.pop('title'),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                draft = self.ready()
                change(draft)
                with self.assertRaisesRegex(ValueError, 'update'):
                    draft.publish(quietly=True)
                self.assertEqual(self.published(draft), [])
                self.assertFalse(self.service.records[draft.id]['is_published'])

    def test_after_the_update_the_changes_are_published(self):
        draft = self.ready()
        draft.metadata.title = 'Another title'
        draft.metadata.custom_fields.code_repository = 'https://example.com/r'
        draft.access['record'] = 'restricted'
        draft.update(quietly=True).publish(quietly=True)
        record = self.zen.get_record(draft.id)
        self.assertEqual(record.title, 'Another title')
        self.assertEqual(record.access['record'], 'restricted')

    def test_refresh_leaves_the_changes_and_the_draft_is_published(self):
        draft = self.ready()
        draft.metadata.title = 'Another title'
        draft.metadata.custom_fields.code_repository = 'https://example.com/r'
        draft.refresh().publish(quietly=True)
        record = self.zen.get_record(draft.id)
        self.assertEqual(record.title, 'A title')
        self.assertIsNone(record.metadata.custom_fields.code_repository)

    def test_a_change_undone_by_hand_is_not_a_change(self):
        draft = self.ready()
        draft.metadata.title = 'Another title'
        draft.metadata.title = 'A title'
        draft.metadata.creators.add('Costa, Bia')
        draft.metadata['creators'].pop()
        draft.metadata.custom_fields.code_repository = 'https://example.com/r'
        draft.metadata.custom_fields.code_repository = None
        draft.access['record'] = 'restricted'
        draft.access['record'] = 'public'
        self.assertTrue(draft.publish(quietly=True).is_published)

    def test_reading_is_not_a_change(self):
        draft = self.ready()
        for name, value in vars(Metadata).items():
            if isinstance(value, property) and name != 'placeholders':
                getattr(draft.metadata, name)
        for name in zen.CustomFields.fields:
            getattr(draft.metadata.custom_fields, name)
        list(draft.metadata.creators)
        len(draft.metadata.locations)
        draft.metadata.get('title')
        self.assertEqual(draft.metadata.placeholders, set())
        draft.access.get('record')
        self.assertIsInstance(draft.errors, list)
        self.assertEqual(draft.files.keys(), ['a.csv'])
        self.assertTrue(draft.publish(quietly=True).is_published)

    def test_a_draft_with_a_license_is_published_after_its_update(self):
        draft = self.fill()
        draft.metadata.rights.add('cc-by-nc-sa-4.0')
        draft.metadata.rights.add(title='My own license')
        draft.update(quietly=True)
        draft.upload_file(self.path('a.csv', b'a'), quietly=True)
        self.assertTrue(draft.publish(quietly=True).is_published)

    def test_the_normal_paths_do_not_raise(self):
        # A DOI reserved after the update
        draft = self.ready().reserve_doi(quietly=True)
        self.assertTrue(draft.publish(quietly=True).is_published)
        # An edit of a published record, with no change, and with a change that was sent
        edit = draft.edit(quietly=True)
        self.assertTrue(edit.publish(quietly=True).is_published)
        edit = edit.edit(quietly=True)
        edit.metadata.title = 'Edited'
        self.assertTrue(edit.update(quietly=True).publish(quietly=True).is_published)
        self.assertEqual(self.zen.get_record(draft.id).title, 'Edited')

    def test_a_draft_loaded_from_a_file_is_published(self):
        path = self.path('draft.json')
        self.ready().to_json(path)
        loaded = self.zen.load_draft(path, quietly=True)
        self.assertTrue(loaded.publish(quietly=True).is_published)

    def test_a_new_version_is_refused_by_the_service_not_by_zen(self):
        record = self.ready().publish(quietly=True)
        version = self.zen.get_record(record.id).new_version(quietly=True)
        version.import_files(quietly=True)
        with self.assertRaisesRegex(InvenioRDMError, 'publication_date'):
            version.publish(quietly=True)
        version.metadata.publication_date = '2024-02-01'
        with self.assertRaises(ValueError):
            version.publish(quietly=True)
        self.assertTrue(version.update(quietly=True).publish(quietly=True).is_published)


class TestAccess(unittest.TestCase):
    def test_access(self):
        self.assertEqual(zen.access_public(), {'record': 'public', 'files': 'public'})
        self.assertEqual(
            zen.access_restricted(True, '2030-01-01'),
            {
                'record': 'restricted',
                'files': 'restricted',
                'embargo': {'active': True, 'until': '2030-01-01'},
            },
        )

    def test_an_embargo_date_with_no_active_given_is_an_active_embargo(self):
        embargo = {'active': True, 'until': '2030-01-01'}
        self.assertEqual(
            zen.access('public', 'restricted', embargo_until='2030-01-01'),
            {'record': 'public', 'files': 'restricted', 'embargo': embargo},
        )
        self.assertEqual(
            zen.access('public', 'public', embargo_until='2030-01-01'),
            {'record': 'public', 'files': 'public', 'embargo': embargo},
        )
        self.assertEqual(
            zen.access_restricted(until='2030-01-01'),
            {'record': 'restricted', 'files': 'restricted', 'embargo': embargo},
        )

    def test_the_reason_goes_with_the_date(self):
        embargo = {'active': True, 'until': '2030-01-01', 'reason': 'A paper'}
        self.assertEqual(
            zen.access_restricted(until='2030-01-01', reason='A paper')['embargo'], embargo
        )
        self.assertEqual(
            zen.access('public', 'restricted', None, '2030-01-01', 'A paper')['embargo'], embargo
        )

    def test_an_embargo_that_is_not_active_stays_so(self):
        embargo = {'active': False, 'until': '2030-01-01'}
        self.assertEqual(zen.access_restricted(False, '2030-01-01')['embargo'], embargo)
        self.assertEqual(
            zen.access_restricted(embargo_active=False, until='2030-01-01')['embargo'], embargo
        )
        self.assertEqual(
            zen.access('public', 'restricted', embargo_active=False, embargo_until='2030-01-01')[
                'embargo'
            ],
            embargo,
        )

    def test_no_embargo_asked_gives_none(self):
        self.assertNotIn('embargo', zen.access('public', 'restricted'))
        self.assertNotIn('embargo', zen.access_public())


class TestAccessSent(ServiceTest):
    def test_an_embargo_with_a_date_is_active_at_the_service(self):
        draft = self.fill()
        draft.access.update(zen.access_restricted(until='2030-01-01'))
        draft.update(quietly=True)
        stored = self.service.records[draft.id]['access']
        self.assertEqual(stored['embargo'], {'active': True, 'until': '2030-01-01'})
        self.assertEqual((stored['record'], stored['files']), ('restricted', 'restricted'))


if __name__ == '__main__':
    unittest.main()
