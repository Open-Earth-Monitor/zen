import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / 'pyproject.toml'
README = ROOT / 'README.md'
MIGRATE = ROOT / 'docs' / 'migrate.md'
MANIFEST = ROOT / 'MANIFEST.in'
RELEASE = ROOT / '.github' / 'workflows' / 'release.yml'
OWNER = 'rolfsimoes'
SHA_USE = re.compile(r'^\s*-?\s*uses:\s*(\S+)\s+#\s*v\d\S*\s*$')


def project_field(name):
    """The text after `name =` in the table `[project]` of pyproject.toml."""
    text = PYPROJECT.read_text(encoding='utf-8')
    table = re.search(r'^\[project\]\n(.*?)(?=^\[|\Z)', text, re.M | re.S).group(1)
    found = re.search(rf'^{name}\s*=\s*(.*?)(?=^\w[\w-]*\s*=|\Z)', table, re.M | re.S)
    return found.group(1) if found else None


def project_urls():
    text = PYPROJECT.read_text(encoding='utf-8')
    table = re.search(r'^\[project\.urls\]\n(.*?)(?=^\[|\Z)', text, re.M | re.S)
    return dict(re.findall(r'^(\w+)\s*=\s*"(.*?)"', table.group(1), re.M)) if table else {}


def readme_text():
    return README.read_text(encoding='utf-8')


def readme_prose():
    """The README without its fenced code blocks, where `](` is code, not a link."""
    return re.sub(r'^```.*?^```', '', readme_text(), flags=re.M | re.S)


def readme_addresses():
    """The targets of the Markdown links and images, and of the `src` and `href` of HTML tags."""
    text = readme_prose()
    found = re.findall(r'\]\(\s*<?([^)\s>]+)', text)
    found += re.findall(r'<(?:img|a)\b[^>]*?\b(?:src|href)\s*=\s*["\']([^"\']+)["\']', text)
    return found


def workflow_code():
    assert RELEASE.is_file(), f'{RELEASE.relative_to(ROOT)} is missing'
    lines = RELEASE.read_text(encoding='utf-8').splitlines()
    return '\n'.join(line for line in lines if not line.lstrip().startswith('#'))


def indent_of(line):
    return len(line) - len(line.lstrip())


def block_of(text, header, indent):
    """The lines under a `header:` key at `indent` spaces, up to the next key at that level."""
    lines = text.splitlines()
    start = None
    for number, line in enumerate(lines):
        if indent_of(line) == indent and line.strip().rstrip(':') == header and line.endswith(':'):
            start = number + 1
            break
    if start is None:
        return None
    body = []
    for line in lines[start:]:
        if line.strip() and indent_of(line) <= indent:
            break
        body.append(line)
    return '\n'.join(body)


def jobs():
    text = workflow_code()
    body = block_of(text, 'jobs', 0)
    assert body is not None, 'no jobs: block'
    names = re.findall(r'^  (\w[\w-]*):\s*$', body, re.M)
    return names, {name: block_of(body, name, 2) for name in names}


def keys_of(block, indent):
    return re.findall(rf'^ {{{indent}}}(\w[\w-]*):', block, re.M)


class TestProject(unittest.TestCase):
    def test_the_name_is_zen_rdm(self):
        self.assertRegex(project_field('name'), r'^"zen-rdm"\s*$', 'the name must be zen-rdm')

    def test_the_description_names_zenodo_and_inveniordm(self):
        description = project_field('description') or ''
        self.assertIn('Zenodo', description)
        self.assertIn('InvenioRDM', description)

    def test_the_links_have_the_repository_the_issues_and_the_documentation(self):
        urls = project_urls()
        self.assertEqual(urls.get('Repository'), 'https://github.com/rolfsimoes/zen')
        self.assertEqual(urls.get('Issues'), 'https://github.com/Open-Earth-Monitor/zen/issues')
        self.assertEqual(urls.get('Documentation'), 'https://rolfsimoes.github.io/zen/')

    def test_there_are_keywords_and_zenodo_is_one(self):
        keywords = project_field('keywords')
        self.assertIsNotNone(keywords, 'pyproject.toml has no keywords')
        self.assertIn('zenodo', re.findall(r'"(.*?)"', keywords))

    def test_the_packages_are_found_as_zen_and_its_modules(self):
        text = PYPROJECT.read_text(encoding='utf-8')
        found = re.search(
            r'^\[tool\.setuptools\.packages\.find\]\n(.*?)(?=^\[|\Z)', text, re.M | re.S
        )
        self.assertRegex(found.group(1), r'(?m)^include = \["zen", "zen\.\*"\]$')

    def test_the_sdist_leaves_tests_out(self):
        self.assertTrue(MANIFEST.is_file(), 'MANIFEST.in is missing')
        self.assertEqual(MANIFEST.read_text(encoding='utf-8').split('\n'), ['prune tests', ''])


class TestReadme(unittest.TestCase):
    def test_it_installs_zen_rdm_from_pypi(self):
        self.assertRegex(readme_text(), r'pip install zen-rdm(?![-\w])')

    def test_it_does_not_install_from_github(self):
        self.assertNotRegex(readme_text(), r'pip install\s+[\'"]?git\+')

    def test_it_tells_who_has_the_package_from_github_to_uninstall_it_first(self):
        self.assertRegex(readme_text(), r'pip uninstall zen(?![-\w])')

    def test_no_link_and_no_image_is_relative(self):
        relative = [
            address
            for address in readme_addresses()
            if not re.match(r'(https?://|#|mailto:)', address)
        ]
        self.assertEqual(relative, [], 'PyPI shows the README out of the repository')

    def test_each_address_of_this_repository_names_a_file_or_a_folder(self):
        pattern = (
            r'https://(?:github\.com/rolfsimoes/zen/(?:blob|tree)/main'
            r'|raw\.githubusercontent\.com/rolfsimoes/zen/main)/?([^\s)"\'#?]*)'
        )
        missing = []
        for address in readme_addresses():
            found = re.match(pattern, address)
            if found and not (ROOT / found.group(1)).exists():
                missing.append(address)
        self.assertEqual(missing, [])


class TestMigrate(unittest.TestCase):
    def test_it_names_the_uninstall_and_the_repair(self):
        text = MIGRATE.read_text(encoding='utf-8')
        self.assertRegex(text, r'pip uninstall zen(?![-\w])')
        self.assertIn('pip install --force-reinstall --no-deps zen-rdm', text)


class TestReleaseWorkflow(unittest.TestCase):
    def test_it_starts_only_when_a_release_is_published(self):
        body = block_of(workflow_code(), 'on', 0)
        self.assertIsNotNone(body, 'no on: block')
        self.assertEqual(keys_of(body, 2), ['release'])
        self.assertRegex(body, r'(?m)^    types:\s*\[\s*published\s*\]\s*$')

    def test_the_jobs_are_check_build_and_publish_in_this_order(self):
        names, blocks = jobs()
        self.assertEqual(names, ['check', 'build', 'publish'])
        self.assertRegex(blocks['build'], r'(?m)^    needs:\s*(\[\s*check\s*\]|check)\s*$')
        self.assertRegex(blocks['publish'], r'(?m)^    needs:\s*(\[\s*build\s*\]|build)\s*$')

    def test_build_and_publish_run_only_for_the_owner(self):
        _, blocks = jobs()
        guard = rf"(?m)^    if:\s*github\.repository_owner\s*==\s*['\"]{OWNER}['\"]\s*$"
        for name in ('build', 'publish'):
            with self.subTest(job=name):
                self.assertRegex(blocks[name] or '', guard, f'{name} has no owner guard')

    def test_publish_uses_the_environment_pypi(self):
        _, blocks = jobs()
        self.assertRegex(blocks['publish'] or '', r'(?m)^    environment:\s*pypi\s*$')

    def test_only_publish_can_write_the_id_token(self):
        names, blocks = jobs()
        top = block_of(workflow_code(), 'permissions', 0)
        self.assertIsNotNone(top, 'no top-level permissions')
        self.assertEqual(re.findall(r'(?m)^\s+([\w-]+):\s*(\S+)\s*$', top), [('contents', 'read')])
        publish = block_of(blocks['publish'] or '', 'permissions', 4)
        self.assertIsNotNone(publish, 'publish has no permissions of its own')
        self.assertEqual(publish.split(), ['id-token:', 'write'])
        for name in names:
            if name != 'publish':
                with self.subTest(job=name):
                    self.assertNotIn('permissions', blocks[name] or '')

    def test_it_has_no_secrets(self):
        text = workflow_code()
        self.assertNotIn('secrets.', text)
        self.assertNotRegex(text, r'(?m)^\s*password\s*:')

    def test_each_action_is_pinned_by_a_sha_with_its_version_in_a_comment(self):
        assert RELEASE.is_file(), f'{RELEASE.relative_to(ROOT)} is missing'
        remote = []
        for line in RELEASE.read_text(encoding='utf-8').splitlines():
            found = re.match(r'\s*-?\s*uses:\s*(\S+)', line)
            if found and not found.group(1).startswith('./'):
                remote.append((found.group(1), line))
        self.assertTrue(remote)
        for use, line in remote:
            with self.subTest(use=use):
                self.assertRegex(use, r'@[0-9a-f]{40}$', 'pin the action by a sha of 40 digits')
                self.assertRegex(line, SHA_USE, 'write the version in a comment after the sha')

    def test_check_calls_check_yml_with_the_tag(self):
        _, blocks = jobs()
        self.assertRegex(
            blocks['check'] or '', r'(?m)^    uses:\s*\./\.github/workflows/check\.yml\s*$'
        )
        self.assertRegex(
            blocks['check'] or '', r'(?m)^\s+tag:\s*\$\{\{\s*github\.ref_name\s*\}\}\s*$'
        )

    def test_build_checks_the_tag_before_it_builds(self):
        build = jobs()[1]['build'] or ''
        self.assertRegex(build, r'fetch-depth:\s*0\b')
        position = build.find('python -m build')
        self.assertNotEqual(position, -1, 'build does not run python -m build')
        ancestor = re.search(r'git merge-base --is-ancestor[^\n]*origin/main', build)
        self.assertTrue(ancestor, 'build does not refuse a tag that is not on main')
        self.assertLess(ancestor.start(), position)
        version = re.search(r'pyproject\.toml', build)
        self.assertTrue(version, 'build does not compare the tag with pyproject.toml')
        self.assertLess(version.start(), position)
        self.assertRegex(build, r'GITHUB_REF_NAME')
        self.assertRegex(build, r'removeprefix\("v"\)|\$\{\w+#v\}')

    def test_build_checks_and_keeps_the_files_in_this_order(self):
        build = jobs()[1]['build'] or ''
        steps = [
            build.find('python -m build'),
            build.find('twine check --strict'),
            build.find('actions/upload-artifact@'),
        ]
        self.assertNotIn(-1, steps, 'build, twine check --strict and upload-artifact are needed')
        self.assertEqual(steps, sorted(steps))

    def test_build_installs_the_wheel_after_the_upload_outside_the_sources(self):
        build = jobs()[1]['build'] or ''
        upload = build.find('actions/upload-artifact@')
        self.assertNotEqual(upload, -1, 'build has no upload-artifact')
        after = build[upload:]
        self.assertRegex(after, r'-m venv', 'the wheel is installed in a new environment')
        self.assertRegex(after, r'\.whl', 'the wheel is installed')
        self.assertIn('cd "$RUNNER_TEMP"', after)
        self.assertIn('__version__', after)
        self.assertIn('GITHUB_REF_NAME', after)
        self.assertLess(after.find('cd "$RUNNER_TEMP"'), after.find('__version__'))

    def test_publish_runs_no_command_and_only_downloads_and_publishes(self):
        publish = jobs()[1]['publish'] or ''
        self.assertNotRegex(publish, r'(?m)^\s*(-\s*)?run:')
        used = re.findall(r'uses:\s*([^@\s]+)@', publish)
        self.assertEqual(used, ['actions/download-artifact', 'pypa/gh-action-pypi-publish'])
        after = publish[publish.find('pypa/gh-action-pypi-publish@') :]
        self.assertNotIn('with:', after, 'the action publishes to PyPI with its defaults')


if __name__ == '__main__':
    unittest.main()
