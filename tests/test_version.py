import re
import subprocess
import sys
import unittest
from pathlib import Path

import zen

PYPROJECT = Path(__file__).resolve().parents[1] / 'pyproject.toml'


class TestVersion(unittest.TestCase):
    def test_the_version_is_the_one_of_the_package(self):
        version = re.search(r'^version = "(.+)"$', PYPROJECT.read_text(encoding='utf-8'), re.M)
        self.assertEqual(zen.__version__, version.group(1))

    def test_the_package_is_imported_without_docstrings(self):
        result = subprocess.run(
            [sys.executable, '-OO', '-c', 'import zen'],
            cwd=PYPROJECT.parent,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
