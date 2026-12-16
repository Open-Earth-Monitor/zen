import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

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
            with patch('zen.utils.download_file', return_value=path) as download:
                self.assertEqual(file.download(dirname), path)
            download.assert_called_once_with('http://example.com/a.txt', path)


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


if __name__ == '__main__':
    unittest.main()
