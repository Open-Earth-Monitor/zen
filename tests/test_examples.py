"""Every example of the project runs. `tests/examples.py` says what an example can use, and when it
fails."""

import contextlib
import json
import os
import unittest

import requests

from tests.examples import (
    KINDS,
    ROOT,
    Document,
    Example,
    documents,
    fake_services,
    read_docstrings,
    read_guide,
    read_notebook,
    run,
)
from zen import Zenodo
from zen.metadata import AccessRight, Dataset


class TestExamples(unittest.TestCase):
    def run_all(self, kind):
        for document in documents(kind):
            with self.subTest(document.name):
                failures = run(document)
                if failures:
                    self.fail('\n'.join([f'{len(failures)} failure(s)', *failures]))

    def test_guides(self):
        self.run_all('guides')

    def test_scripts(self):
        self.run_all('scripts')

    def test_notebooks(self):
        self.run_all('notebooks')

    def test_docstrings(self):
        self.run_all('docstrings')

    def test_the_metadata_file(self):
        path = ROOT / 'examples' / 'metadata.json'
        meta = Dataset.from_file(str(path))
        self.assertIn(meta.access_right.data, AccessRight.access_rights)


class TestReaders(unittest.TestCase):
    def test_each_file_with_examples_is_read(self):
        found = {kind: {document.path for document in documents(kind)} for kind in KINDS}
        self.assertEqual(
            found['guides'],
            {
                'README.md',
                'docs/design-0.7.md',
                'docs/migrate.md',
                'docs/old-api.md',
                'docs/settings.md',
            },
        )
        self.assertEqual(found['scripts'], {'examples/draft.py', 'examples/example.py'})
        self.assertEqual(
            found['notebooks'],
            {f'examples/{path.name}' for path in (ROOT / 'examples').glob('*.ipynb')},
        )
        self.assertIn('zen/record.py', found['docstrings'])

    def test_each_python_block_of_a_guide_is_read(self):
        for path in {document.path for document in documents('guides')}:
            text = (ROOT / path).read_text(encoding='utf-8')
            read = sum(len(document.examples) for document in read_guide(path, text))
            self.assertEqual(read, text.count('```python'), path)

    def test_each_prompt_of_a_docstring_is_read(self):
        for path in (ROOT / 'zen').glob('*.py'):
            text = path.read_text(encoding='utf-8')
            prompts = {
                n for n, line in enumerate(text.split('\n'), 1) if line.strip()[:4] == '>>> '
            }
            examples = [e for d in read_docstrings(f'zen/{path.name}', text) for e in d.examples]
            read = {example.line for example in examples if example.shown}
            # doctest leaves out the lines that have only a comment
            lines = text.split('\n')
            comments = {n for n in prompts if lines[n - 1].strip()[4:].startswith('#')}
            self.assertEqual(read, prompts - comments, path.name)

    def test_a_docstring_gives_its_blocks_and_its_prompts_in_order_with_their_lines(self):
        text = '"""A module::\n\n    a = 1\n\nText.\n\n>>> a\n1\n\n"""\n'
        (document,) = read_docstrings('zen/utils.py', text)
        self.assertEqual([example.line for example in document.examples], [2, 7])
        self.assertEqual(run(document), [])

    def test_before_and_after_are_two_documents(self):
        text = 'Before:\n\n```python\nx = 1\n```\n\nAfter:\n\n```python\nx\n```\n'
        before, after = read_guide('a.md', text)
        self.assertEqual((before.name, after.name), ('a.md (Before)', 'a.md (After)'))
        self.assertEqual(run(before), [])
        self.assertIn("a.md:10: NameError: name 'x'", run(after)[0])


class TestRunner(unittest.TestCase):
    """An example that is wrong fails, and the failure says where."""

    def guide(self, *blocks, path='a.md'):
        return run(Document(path, [Example(block, 1) for block in blocks]))

    def shown(self, text, path='zen/utils.py'):
        (document,) = read_docstrings(path, f'"""\n{text}\n"""\n')
        return run(document)

    def assert_one(self, failures, *texts):
        self.assertEqual(len(failures), 1, failures)
        for text in texts:
            self.assertIn(text, failures[0])

    def test_an_error_names_the_file_the_line_and_the_error(self):
        (document,) = read_guide('a.md', 'A text\n\n```python\nx = 1\nx / 0\n```\n')
        self.assert_one(run(document), 'a.md:5: ZeroDivisionError')

    def test_a_syntax_error(self):
        self.assert_one(self.guide('x = 1\nx = dict(a=1, ...)'), 'a.md:2: SyntaxError')

    def test_the_next_examples_run_after_a_failure(self):
        self.assertEqual(len(self.guide('1 / 0', 'x = 1', 'x / 0')), 2)

    def test_a_warning_of_update(self):
        block = (
            'import os\nfrom zen import Zenodo\n'
            "zen = Zenodo(Zenodo.sandbox_url, os.environ['ZENODO_TOKEN'])\n"
            'draft = zen.create_draft()\ndraft.update()'
        )
        self.assert_one(self.guide(block), 'a.md:5: UserWarning', 'metadata.title')

    def test_the_old_api_is_only_for_the_old_documents(self):
        block = "from zen import LocalFiles\nds = LocalFiles(['data.csv'])"
        self.assert_one(self.guide(block), 'a.md:2: DeprecationWarning', 'LocalFiles')
        self.assert_one(self.guide(block), 'DeprecationWarning')  # Again in each document
        self.assertEqual(self.guide(block, path='docs/old-api.md'), [])
        self.assertEqual(run(Document('a.md', [Example(block, 1)], 'Before')), [])

    def test_a_printed_output_is_compared(self):
        text = '```python\nprint(1,  2)\n```\n\n```text\n{}\n```\n'
        for output, failures in (('1 2', 0), ('1 ...', 0), ('1 3', 1)):
            with self.subTest(output):
                (document,) = read_guide('a.md', text.replace('{}', output))
                self.assertEqual(len(run(document)), failures)

    def test_a_shown_value_is_compared(self):
        self.assertEqual(self.shown(">>> size_text(1500)\n'1.5 KB'"), [])
        self.assert_one(self.shown(">>> size_text(1500)\n'2 KB'"), 'zen/utils.py:2', "'1.5 KB'")

    def test_a_set_is_refused_even_when_it_is_equal(self):
        self.assert_one(self.shown(">>> {'a', 'b'}\n{'a', 'b'}"), 'sorted')

    def test_the_output_of_a_request_is_not_compared(self):
        self.assertEqual(self.shown(">>> zen.get_record('1234').title\n'Another'"), [])

    def test_an_error_on_purpose(self):
        head = 'Traceback (most recent call last):\n    ...\n'
        self.assertEqual(self.shown(f'>>> 1 / 0\n{head}ZeroDivisionError: division by zero'), [])
        self.assert_one(self.shown(f'>>> 1 / 1\n{head}ZeroDivisionError: ...'), 'no error')
        self.assert_one(self.shown(f'>>> 1 / 0\n{head}ValueError: ...'), 'ZeroDivisionError')
        wrong = ">>> from zen import Zenodo\n>>> bad = Zenodo(Zenodo.sandbox_url, 'wrong_token')\n"
        error = f'>>> bad.create_draft()\n{head}zen.errors.InvenioRDMError: Any text'
        self.assertEqual(self.shown(wrong + error), [])

    def test_another_host_is_refused(self):
        block = "import requests\nrequests.get('https://example.com/a')"
        self.assert_one(self.guide(block), 'a.md:2: OtherHost', 'https://example.com/a')

    def test_a_notebook_is_clean(self):
        def notebook(**cell):
            cell = {'cell_type': 'code', 'source': ['x = 1\n', 'x'], 'outputs': [], **cell}
            text = {'cell_type': 'markdown', 'source': ['Text']}
            (document,) = read_notebook('a.ipynb', json.dumps({'cells': [text, cell]}))
            return run(document)

        self.assertEqual(notebook(execution_count=None), [])
        self.assert_one(notebook(execution_count=3), 'a.ipynb, cell 2: it has an execution count')
        self.assert_one(notebook(outputs=[{'output_type': 'stream'}]), 'cell 2: it has a saved')
        self.assert_one(notebook(source=['x = 1\n', 'y']), 'a.ipynb, cell 2, line 2: NameError')

    def test_a_notebook_starts_in_its_folder_and_the_others_do_not(self):
        here, root = "open('file1.csv').close()", "open('examples/file1.csv').close()"
        self.assertEqual(self.guide(here, path='examples/a.ipynb'), [])
        self.assert_one(self.guide(root, path='examples/a.ipynb'), 'FileNotFoundError')
        for path in ('a.md', 'examples/a.py'):
            with self.subTest(path):
                self.assertEqual(self.guide(root, path=path), [])
                self.assert_one(self.guide(here, path=path), 'FileNotFoundError')

    def test_nothing_stays_after_a_run(self):
        folder, environment, send = os.getcwd(), dict(os.environ), requests.Session.send
        self.guide("import os\nos.environ['A_NEW_ONE'] = 'x'\nopen('new.txt', 'w').close()")
        self.assertEqual(self.guide("import os\nassert not os.path.exists('new.txt')"), [])
        self.assertEqual(os.getcwd(), folder)
        self.assertEqual(dict(os.environ) == environment, True)  # Shows no value when it fails
        self.assertIs(requests.Session.send, send)

    def test_another_run_replaces_texts_and_takes_other_services(self):
        used = []

        @contextlib.contextmanager
        def services():
            with fake_services():
                yield used.append(True)

        document = Document('a.md', [Example("assert 'new' == 'old'", 1)])
        self.assertEqual(run(document, services, replace={'new': 'old'}), [])
        self.assertEqual(used, [True])


class TestServices(unittest.TestCase):
    def setUp(self):
        services = fake_services()
        self.services = services.__enter__()
        self.addCleanup(services.__exit__, None, None, None)

    def test_the_links_have_the_public_address(self):
        record = Zenodo().get_record('4996812')
        links = [*record.links.values(), *next(iter(record.files)).links.values()]
        for link in links:
            self.assertTrue(link.startswith('https://zenodo.org/'), link)

    def test_the_tokens(self):
        for token in ('your_access_token', 'your_api_token', 'your_token'):
            Zenodo(Zenodo.sandbox_url, token).create_draft(quietly=True)
        for url, token in ((Zenodo.sandbox_url, 'wrong_token'), (Zenodo.url, 'your_token')):
            with self.subTest(url), self.assertRaisesRegex(Exception, '403'):
                Zenodo(url, token).create_draft(quietly=True)


if __name__ == '__main__':
    unittest.main()
