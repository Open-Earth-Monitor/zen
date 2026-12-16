import re
import unittest
from pathlib import Path

import zen

PYPROJECT = Path(__file__).resolve().parents[1] / 'pyproject.toml'


class TestVersion(unittest.TestCase):
    def test_the_version_is_the_one_of_the_package(self):
        version = re.search(r'^version = "(.+)"$', PYPROJECT.read_text(encoding='utf-8'), re.M)
        self.assertEqual(zen.__version__, version.group(1))


if __name__ == '__main__':
    unittest.main()
