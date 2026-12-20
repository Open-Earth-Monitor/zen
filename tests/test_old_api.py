import unittest
import warnings

import zen
import zen.metadata
from zen import utils


class TestOldApiWarnings(unittest.TestCase):
    def setUp(self):
        utils._warned.clear()
        self.addCleanup(utils._warned.clear)
        self.zen = zen.Zenodo(zen.Zenodo.sandbox_url, 'a-token')

    def caught(self, function):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            function()
        return caught

    def test_the_old_api_names_the_new_way_and_the_guide(self):
        cases = [
            (lambda: self.zen.depositions, 'zen.create_draft()'),
            (lambda: self.zen.licenses, "zen.vocabulary('licenses')"),
            (lambda: zen.LocalFiles([]), 'DatasetRecord'),
            (lambda: zen.metadata.Dataset(), 'zen.Metadata(resource_type=...)'),
        ]
        for function, new in cases:
            with self.subTest(new=new):
                (warning,) = self.caught(function)
                self.assertIs(warning.category, DeprecationWarning)
                self.assertIn(new, str(warning.message))
                self.assertIn('docs/migrate.md', str(warning.message))

    def test_once_in_a_session(self):
        self.assertEqual(len(self.caught(lambda: self.zen.depositions)), 1)
        self.assertEqual(self.caught(lambda: self.zen.depositions), [])

    def test_the_warning_points_to_the_caller(self):
        (warning,) = self.caught(lambda: zen.LocalFiles([]))
        self.assertEqual(warning.filename, __file__)

    def test_the_new_api_does_not_warn(self):
        self.assertEqual(self.caught(lambda: zen.Metadata(title='x')), [])
