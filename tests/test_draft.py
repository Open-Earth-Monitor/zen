import inspect
import os
import tempfile
import unittest
from unittest.mock import patch

import zen
from tests.fake_service import NATIVE, TOKEN, FakeService
from zen import InvenioRDM, InvenioRDMError, Zenodo
from zen.errors import UploadError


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

    def path(self, name, content=None):
        path = os.path.join(self.dir, name)
        if content is not None:
            with open(path, 'wb') as file:
                file.write(content)
        return path

    def draft(self):
        return self.zen.create_draft(quietly=True)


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

    def test_update_sends_the_metadata_and_keeps_the_doi(self):
        draft = self.draft().reserve_doi(quietly=True)
        draft.metadata['title'] = 'A title'
        draft.update(quietly=True)
        again = self.zen.get_draft(draft.id)
        self.assertEqual(again.title, 'A title')
        self.assertEqual(again.doi, f'10.5072/{draft.id}')
        self.assertEqual(draft.errors, [])

    def test_a_license_can_be_sent_back(self):
        draft = self.draft()
        draft.metadata.update(
            title='A title', rights=[{'id': 'cc-by-nc-sa-4.0'}, {'title': {'en': 'My own license'}}]
        )
        draft.update(quietly=True)
        self.assertIn('icon', draft.metadata['rights'][0])
        draft.update(quietly=True)
        self.assertEqual(draft.errors, [])
        self.assertEqual(draft.metadata['rights'][1]['title'], {'en': 'My own license'})

    def test_update_warns_about_invalid_fields(self):
        draft = self.draft()
        with self.assertWarnsRegex(UserWarning, 'metadata.title: Missing data'):
            draft.update(quietly=True)
        self.assertEqual(draft.errors[0]['field'], 'metadata.title')

    def test_publish_edit_and_new_version(self):
        draft = self.draft()
        self.assertFalse(draft.is_published)
        draft.publish(quietly=True)
        self.assertTrue(draft.is_published)
        self.assertFalse(draft.is_editing)
        record = self.zen.get_record(draft.id)
        version = record.new_version(quietly=True)
        self.assertNotEqual(version.id, record.id)
        self.assertEqual(version.concept_id, record.concept_id)
        self.assertTrue(record.edit(quietly=True).is_editing)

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


if __name__ == '__main__':
    unittest.main()
