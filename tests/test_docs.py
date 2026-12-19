import importlib
import re
import unittest
from pathlib import Path

import zen

ROOT = Path(__file__).resolve().parents[1]
SPHINX = ROOT / 'sphinx'
MODULES = sorted(path.stem for path in (ROOT / 'zen').glob('*.py') if path.stem != '__init__')


class TestSphinxPages(unittest.TestCase):
    def test_each_module_has_a_page_with_its_automodule(self):
        for name in MODULES:
            with self.subTest(module=name):
                page = SPHINX / f'{name}.rst'
                self.assertTrue(page.is_file(), f'sphinx/{name}.rst is missing')
                self.assertIn(f'automodule:: zen.{name}', page.read_text(encoding='utf-8'))

    def test_each_module_is_in_the_toctree_of_modules(self):
        lines = (SPHINX / 'modules.rst').read_text(encoding='utf-8').splitlines()
        entries = {line.strip() for line in lines}
        for name in MODULES:
            with self.subTest(module=name):
                self.assertIn(name, entries)


class TestSite(unittest.TestCase):
    def test_the_pages_are_of_this_version(self):
        """A new version needs the pages of `docs/` built again, with `deploy.sh`."""
        for name in ('index', 'modules', 'management', 'record'):
            with self.subTest(page=name):
                page = ROOT / 'docs' / f'{name}.html'
                self.assertTrue(page.is_file(), f'docs/{name}.html is missing')
                text = f'zen {zen.__version__} documentation'
                message = f'docs/{name}.html is not of {zen.__version__}: run deploy.sh'
                self.assertTrue(text in page.read_text('utf-8'), message)

    def test_the_help_of_a_property_keeps_its_order_in_the_pages(self):
        """Sphinx reads the first line of a property as `type: text`, and swaps the two parts. A
        colon in double backticks is safe."""
        for module in MODULES:
            for cls in vars(importlib.import_module(f'zen.{module}')).values():
                if not isinstance(cls, type) or cls.__module__ != f'zen.{module}':
                    continue
                for name, value in vars(cls).items():
                    if isinstance(value, property) and value.__doc__:
                        line = re.sub('``.*?``', '', value.__doc__.strip().split('\n')[0])
                        with self.subTest(f'{module}.{cls.__name__}.{name}'):
                            self.assertNotRegex(
                                line, r'(?<!:):(?!:)\s*\S', 'put the colon in double backticks'
                            )


if __name__ == '__main__':
    unittest.main()
