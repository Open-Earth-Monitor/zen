import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / 'deploy.sh'

PIP = '#!/bin/bash\necho "pip $*" >> "$STANDIN_LOG"\n'
GIT = '#!/bin/bash\necho "git $*" >> "$STANDIN_LOG"\n'
MAKE = """#!/bin/bash
echo "make $*" >> "$STANDIN_LOG"
case "$1" in
clean)
    rm -fr sphinx/_build
    ;;
html)
    [ -n "$STANDIN_FAIL_BUILD" ] && exit 2
    mkdir -p sphinx/_build/html/_static
    echo new > sphinx/_build/html/index.html
    echo new > sphinx/_build/html/_static/new.css
    ;;
esac
"""


def snapshot(folder):
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(Path(folder).rglob('*'))
        if path.is_file()
    }


class TestDeploy(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.project = root / 'project'
        self.elsewhere = root / 'elsewhere'
        self.bin = root / 'bin'
        self.log = root / 'calls.log'
        for folder in (self.project, self.elsewhere, self.bin):
            folder.mkdir()
        shutil.copy(DEPLOY, self.project / 'deploy.sh')
        for name, text in (('pip', PIP), ('make', MAKE), ('git', GIT)):
            stand_in = self.bin / name
            stand_in.write_text(text, encoding='utf-8')
            stand_in.chmod(0o755)
        docs = self.project / 'docs'
        (docs / '_static').mkdir(parents=True)
        (docs / 'guide.md').write_text('# Guide\nwritten by hand\n', encoding='utf-8')
        (docs / 'old.html').write_text('old page\n', encoding='utf-8')
        (docs / '_static' / 'old.css').write_text('old style\n', encoding='utf-8')
        (docs / '.nojekyll').write_text('', encoding='utf-8')

    def run_script(self, fail_build=False, cwd=None):
        env = dict(os.environ)
        env['PATH'] = f'{self.bin}{os.pathsep}{env["PATH"]}'
        env['STANDIN_LOG'] = str(self.log)
        env['STANDIN_FAIL_BUILD'] = '1' if fail_build else ''
        return subprocess.run(
            ['bash', str(self.project / 'deploy.sh')],
            cwd=cwd or self.project,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self):
        if not self.log.exists():
            return []
        return self.log.read_text(encoding='utf-8').splitlines()

    def committed(self):
        return any(line.startswith('git commit') for line in self.calls())

    def check_good_run(self, result):
        docs = self.project / 'docs'
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (docs / 'guide.md').read_text(encoding='utf-8'), '# Guide\nwritten by hand\n'
        )
        self.assertFalse((docs / 'old.html').exists())
        self.assertFalse((docs / '_static' / 'old.css').exists())
        self.assertTrue((docs / 'index.html').is_file())
        self.assertTrue((docs / '_static' / 'new.css').is_file())
        self.assertTrue((docs / '.nojekyll').is_file())
        self.assertIn('git add docs', self.calls())
        commit = next(line for line in self.calls() if line.startswith('git commit'))
        self.assertTrue(commit.endswith(' -- docs'), commit)  # Other staged files stay out

    def test_a_good_run_keeps_the_guides_and_replaces_the_html(self):
        self.check_good_run(self.run_script())

    def test_a_failed_build_leaves_docs_as_it_was_and_commits_nothing(self):
        before = snapshot(self.project / 'docs')
        result = self.run_script(fail_build=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(snapshot(self.project / 'docs'), before)
        self.assertFalse(self.committed())

    def test_the_script_works_when_started_from_another_folder(self):
        result = self.run_script(cwd=self.elsewhere)
        self.check_good_run(result)
        self.assertEqual(list(self.elsewhere.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
