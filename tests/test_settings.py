import contextlib
import importlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import zen

ROOT = Path(__file__).resolve().parent.parent

# name, default, kind of value
OPTIONS = [
    ('requests.connect_timeout', 60, 'number'),
    ('requests.read_timeout', 900, 'number'),
    ('requests.send_timeout', 600, 'number'),
    ('requests.read_tries', 5, 'whole'),
    ('requests.read_delay', 1, 'number'),
    ('rate_limit.max_waits', 5, 'whole'),
    ('rate_limit.max_wait', 3700, 'number'),
    ('rate_limit.default_wait', 60, 'number'),
    ('upload.max_tries', 15, 'whole'),
    ('upload.min_delay', 10, 'number'),
    ('upload.max_delay', 60, 'number'),
    ('upload.same_error_tries', 3, 'whole'),
    ('upload.same_error_seconds', 10, 'number'),
    ('files.chunk_size', 1048576, 'whole'),
    ('files.temp_folder', '.zen', 'text'),
    ('dataset.record_limit', 50000000000, 'whole'),
    ('log.level', 'INFO', 'text'),
]
DEFAULTS = {name: default for name, default, _ in OPTIONS}
KINDS = {name: kind for name, _, kind in OPTIONS}

# name: values accepted (the last one, and one more), values refused (the first one, and one more)
LIMITS = {
    'requests.connect_timeout': ([0.001, 5], [0, -1]),
    'requests.read_timeout': ([0.001, 5], [0, -1]),
    'requests.send_timeout': ([0.001, 5], [0, -1]),
    'requests.read_tries': ([1, 7], [0, -1]),
    'requests.read_delay': ([0, 2.5], [-1, -0.5]),
    'rate_limit.max_waits': ([0, 7], [-1]),
    'rate_limit.max_wait': ([0, 7.5], [-1, -0.5]),
    'rate_limit.default_wait': ([0.001, 5], [0, -1]),
    'upload.max_tries': ([1, 20], [0, -1]),
    'upload.min_delay': ([0, 5], [-1]),
    'upload.max_delay': ([10, 100], [-1]),
    'upload.same_error_tries': ([2, 9], [1, 0]),
    'upload.same_error_seconds': ([0, 3.5], [-1]),
    'files.chunk_size': ([1024, 4096], [1023, 0]),
    'files.temp_folder': (['x', 'a/b'], ['']),
    'dataset.record_limit': ([1, 10], [0, -1]),
    'log.level': (['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'], ['TRACE', 'NOTSET', '']),
}

# a value of a wrong type, in TOML
WRONG_TYPES = {
    'number': ['true', '"5"', '[5]'],
    'whole': ['true', '"5"', '2.5', '[5]'],
    'text': ['5', 'true', '2.5', '["x"]'],
}

FAKE = 'ZEN-FAKE-VALUE-123'


def toml_value(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return json.dumps(value)
    return repr(value)


def option_file(name, value):
    section, key = name.split('.')
    return f'[{section}]\n{key} = {toml_value(value)}\n'


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='zen-settings-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.xdg = os.path.join(self.tmp, 'xdg')
        self.home = os.path.join(self.tmp, 'home')
        self.appdata = os.path.join(self.tmp, 'appdata')
        os.makedirs(self.xdg)
        os.makedirs(self.home)
        os.makedirs(self.appdata)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('ZEN_CONFIG', None)
        os.environ['XDG_CONFIG_HOME'] = self.xdg
        os.environ['APPDATA'] = self.appdata
        os.environ['HOME'] = self.home
        os.environ['USERPROFILE'] = self.home
        logger = logging.getLogger('zen')
        level = logger.level
        self.addCleanup(logger.setLevel, level)
        self.settings = importlib.import_module('zen.settings')
        self.addCleanup(self.reset)
        self.reset()

    def reset(self):
        """Puts the settings in memory back to the defaults, with the folders still isolated."""
        os.environ.pop('ZEN_CONFIG', None)
        shutil.rmtree(self.xdg, ignore_errors=True)
        os.makedirs(self.xdg, exist_ok=True)
        try:
            self.settings.configure(None)
        except Exception:  # The test may have left a wrong file behind
            pass

    def write(self, text, name='config.toml'):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
        return path

    def use(self, text, name='config.toml'):
        path = self.write(text, name)
        self.settings.configure(path)
        return path

    def user_file_path(self):
        return os.path.join(self.xdg, 'zen', 'config.toml')

    def write_user_file(self, text):
        path = self.user_file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)
        return path

    def fails(self, text, *needles, name='config.toml', error=ValueError):
        """The file is refused with the error, and the text names the file and each needle."""
        path = self.write(text, name)
        with self.assertRaises(error) as caught:
            self.settings.configure(path)
        message = str(caught.exception)
        self.assertIn(path, message)
        for needle in needles:
            self.assertIn(needle, message)
        return path, message

    def run_python(self, *arguments, env=None):
        environment = dict(os.environ)
        environment.update(env or {})
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        return subprocess.run(
            [sys.executable, *arguments],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def lines_of_main(self, arguments=()):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.settings.main(list(arguments))
        return code, output.getvalue().splitlines()


class DefaultsFileTest(SettingsTest):
    def defaults_path(self):
        return Path(zen.__file__).with_name('defaults.toml')

    def flat(self, data):
        return {
            f'{section}.{key}': value
            for section, table in data.items()
            for key, value in table.items()
        }

    def test_the_defaults_file_is_in_the_package(self):
        self.assertTrue(self.defaults_path().is_file())
        self.assertEqual(Path(self.settings.__file__).parent, self.defaults_path().parent)

    def test_pyproject_puts_the_defaults_file_in_the_wheel(self):
        data = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
        package_data = data['tool']['setuptools']['package-data']
        self.assertIn('defaults.toml', package_data['zen'])

    def test_the_defaults_file_has_exactly_the_options_of_the_table(self):
        data = tomllib.loads(self.defaults_path().read_text(encoding='utf-8'))
        self.assertEqual(self.flat(data), DEFAULTS)

    def test_each_option_of_the_defaults_file_has_a_comment_above_it(self):
        lines = self.defaults_path().read_text(encoding='utf-8').splitlines()
        found = []
        for number, line in enumerate(lines):
            match = re.match(r'^(\w+)\s*=', line)
            if match:
                found.append(match.group(1))
                self.assertTrue(
                    number > 0 and lines[number - 1].lstrip().startswith('#'),
                    f'no comment above {match.group(1)}',
                )
        self.assertEqual(len(found), len(OPTIONS))

    def test_the_defaults_have_the_types_of_the_table(self):
        for name, default, kind in OPTIONS:
            with self.subTest(name):
                value = self.settings.default(name)
                self.assertEqual(value, default)
                if kind == 'text':
                    self.assertIsInstance(value, str)
                else:
                    self.assertIsInstance(value, int | float)
                    self.assertNotIsInstance(value, bool)
                if kind == 'whole':
                    self.assertIsInstance(value, int)


class ReadingTest(SettingsTest):
    def test_with_no_file_every_value_is_the_default_and_its_source_is_default(self):
        for name, default, _ in OPTIONS:
            with self.subTest(name):
                self.assertEqual(self.settings.get(name), default)
                self.assertEqual(self.settings.default(name), default)
                self.assertEqual(self.settings.source(name), 'default')

    def test_an_unknown_name_is_a_key_error(self):
        for name in ('nothing', 'upload.nothing', 'nothing.max_tries', ''):
            for function in (self.settings.get, self.settings.default, self.settings.source):
                with self.subTest(name=name, function=function.__name__):
                    with self.assertRaises(KeyError):
                        function(name)

    def test_a_file_changes_only_what_it_has(self):
        path = self.use('[upload]\nmax_tries = 4\n')
        self.assertEqual(self.settings.get('upload.max_tries'), 4)
        self.assertEqual(self.settings.source('upload.max_tries'), path)
        self.assertEqual(self.settings.default('upload.max_tries'), 15)
        for name, default, _ in OPTIONS:
            if name != 'upload.max_tries':
                with self.subTest(name):
                    self.assertEqual(self.settings.get(name), default)
                    self.assertEqual(self.settings.source(name), 'default')

    def test_a_path_like_file_is_accepted_and_its_source_is_a_string(self):
        path = self.write('[upload]\nmax_tries = 4\n')
        self.settings.configure(Path(path))
        self.assertEqual(self.settings.get('upload.max_tries'), 4)
        self.assertEqual(self.settings.source('upload.max_tries'), path)

    def test_a_whole_number_is_accepted_where_the_default_is_a_decimal(self):
        self.use('[requests]\nconnect_timeout = 7\nread_timeout = 2.5\n')
        self.assertEqual(self.settings.get('requests.connect_timeout'), 7)
        self.assertEqual(self.settings.get('requests.read_timeout'), 2.5)

    def test_an_empty_file_and_a_file_of_comments_change_nothing(self):
        for text in ('', '\n\n', '# only a comment\n# another one\n'):
            with self.subTest(text=text):
                path = self.use(text)
                for name, default, _ in OPTIONS:
                    self.assertEqual(self.settings.get(name), default)
                    self.assertEqual(self.settings.source(name), 'default')
                self.assertTrue(os.path.exists(path))

    def test_empty_sections_change_nothing(self):
        self.use('[upload]\n[files]\n')
        self.assertEqual(self.settings.get('upload.max_tries'), 15)

    def test_a_file_with_a_bom_is_read(self):
        path = self.write('')
        with open(path, 'wb') as handle:
            handle.write(b'\xef\xbb\xbf[upload]\nmax_tries = 4\n')
        self.settings.configure(path)
        self.assertEqual(self.settings.get('upload.max_tries'), 4)

    def test_a_file_with_a_value_of_text_keeps_the_text(self):
        self.use('[files]\ntemp_folder = "my folder/\u00e9"\n')
        self.assertEqual(self.settings.get('files.temp_folder'), 'my folder/\u00e9')

    def test_configure_gives_nothing_back(self):
        path = self.write('')
        self.assertIsNone(self.settings.configure(path))
        self.assertIsNone(self.settings.configure(None))

    def test_zen_configure_is_the_same_function(self):
        self.assertIs(zen.configure, self.settings.configure)
        zen.configure(self.write('[upload]\nmax_tries = 4\n'))
        self.assertEqual(self.settings.get('upload.max_tries'), 4)

    def test_a_missing_file_given_to_configure_is_a_file_not_found_error(self):
        path = os.path.join(self.tmp, 'missing.toml')
        with self.assertRaises(FileNotFoundError) as caught:
            self.settings.configure(path)
        self.assertIn(path, str(caught.exception))

    def test_a_missing_file_of_the_user_is_no_error(self):
        self.settings.configure(None)
        self.assertEqual(self.settings.get('upload.max_tries'), 15)
        self.assertFalse(os.path.exists(self.user_file_path()))

    def test_zen_config_that_names_a_missing_file_is_an_error_that_names_it(self):
        path = os.path.join(self.tmp, 'missing.toml')
        os.environ['ZEN_CONFIG'] = path
        with self.assertRaises(FileNotFoundError) as caught:
            self.settings.configure(None)
        self.assertIn('ZEN_CONFIG', str(caught.exception))
        self.assertIn(path, str(caught.exception))


class OrderTest(SettingsTest):
    def test_the_file_of_the_user_is_used_when_there_is_nothing_else(self):
        path = self.write_user_file('[requests]\nread_tries = 2\n')
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 2)
        self.assertEqual(self.settings.source('requests.read_tries'), path)

    def test_zen_config_wins_over_the_file_of_the_user(self):
        self.write_user_file('[requests]\nread_tries = 2\n')
        path = self.write('[requests]\nread_tries = 3\n', 'other.toml')
        os.environ['ZEN_CONFIG'] = path
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 3)
        self.assertEqual(self.settings.source('requests.read_tries'), path)

    def test_the_file_given_to_configure_wins_over_zen_config(self):
        self.write_user_file('[requests]\nread_tries = 2\n')
        os.environ['ZEN_CONFIG'] = self.write('[requests]\nread_tries = 3\n', 'other.toml')
        path = self.use('[requests]\nread_tries = 4\n')
        self.assertEqual(self.settings.get('requests.read_tries'), 4)
        self.assertEqual(self.settings.source('requests.read_tries'), path)

    def test_the_files_are_not_merged(self):
        self.write_user_file('[requests]\nread_tries = 2\n')
        os.environ['ZEN_CONFIG'] = self.write('[upload]\nmax_tries = 3\n', 'other.toml')
        self.use('[files]\nchunk_size = 2048\n')
        self.assertEqual(self.settings.get('files.chunk_size'), 2048)
        self.assertEqual(self.settings.get('upload.max_tries'), 15)
        self.assertEqual(self.settings.get('requests.read_tries'), 5)

    def test_zen_config_when_empty_is_as_not_set(self):
        self.write_user_file('[requests]\nread_tries = 2\n')
        os.environ['ZEN_CONFIG'] = ''
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 2)

    def test_configure_none_goes_back_to_the_file_of_the_user(self):
        self.write_user_file('[requests]\nread_tries = 2\n')
        self.use('[requests]\nread_tries = 4\n')
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 2)

    def test_configure_none_reads_the_file_again(self):
        path = self.write_user_file('[requests]\nread_tries = 2\n')
        self.settings.configure(None)
        self.write_user_file('[requests]\nread_tries = 3\n')
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 3)
        os.remove(path)
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 5)

    def test_a_file_is_read_once(self):
        path = self.use('[requests]\nread_tries = 4\n')
        self.write('[requests]\nread_tries = 6\n')
        self.assertEqual(self.settings.get('requests.read_tries'), 4)
        self.assertEqual(self.settings.source('requests.read_tries'), path)

    def test_the_current_folder_is_not_read(self):
        folder = os.path.join(self.tmp, 'work')
        os.makedirs(folder)
        with open(os.path.join(folder, 'config.toml'), 'w', encoding='utf-8') as handle:
            handle.write('[requests]\nread_tries = 9\n')
        with open(os.path.join(folder, 'zen.toml'), 'w', encoding='utf-8') as handle:
            handle.write('[requests]\nread_tries = 9\n')
        before = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, before)
        self.settings.configure(None)
        self.assertEqual(self.settings.get('requests.read_tries'), 5)
        self.assertEqual(self.settings.source('requests.read_tries'), 'default')


class UserFileTest(SettingsTest):
    def test_zen_config_is_the_file_of_the_user(self):
        path = os.path.join(self.tmp, 'mine.toml')
        os.environ['ZEN_CONFIG'] = path
        self.assertEqual(self.settings.user_file(), path)

    def test_with_xdg_config_home_the_file_is_in_its_zen_folder(self):
        self.assertEqual(Path(self.settings.user_file()), Path(self.xdg) / 'zen' / 'config.toml')

    def test_an_empty_zen_config_is_as_not_set(self):
        os.environ['ZEN_CONFIG'] = ''
        self.assertEqual(Path(self.settings.user_file()), Path(self.xdg) / 'zen' / 'config.toml')

    @unittest.skipIf(os.name == 'nt', 'the home of the user has another place on Windows')
    def test_without_xdg_config_home_the_file_is_in_dot_config_of_the_home(self):
        os.environ.pop('XDG_CONFIG_HOME')
        self.assertEqual(
            Path(self.settings.user_file()), Path(self.home) / '.config' / 'zen' / 'config.toml'
        )

    @unittest.skipUnless(os.name == 'nt', 'only Windows uses APPDATA')
    def test_on_windows_the_file_is_in_appdata(self):
        self.assertEqual(
            Path(self.settings.user_file()), Path(self.appdata) / 'zen' / 'config.toml'
        )

    def test_the_file_of_the_user_is_a_string_and_is_not_created(self):
        self.assertIsInstance(self.settings.user_file(), str)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, 'zen')))
        self.assertEqual(os.listdir(self.home), [])


class RulesTest(SettingsTest):
    def test_the_last_accepted_value_of_each_option_is_taken(self):
        for name, (accepted, _) in LIMITS.items():
            for value in accepted:
                with self.subTest(name=name, value=value):
                    self.use(option_file(name, value))
                    self.assertEqual(self.settings.get(name), value)

    def test_the_first_refused_value_of_each_option_is_an_error_with_the_file_and_the_name(self):
        for name, (_, refused) in LIMITS.items():
            for value in refused:
                with self.subTest(name=name, value=value):
                    self.fails(option_file(name, value), name)

    def test_a_value_of_a_wrong_type_is_an_error_with_the_file_and_the_name(self):
        for name, _, kind in OPTIONS:
            for value in WRONG_TYPES[kind]:
                with self.subTest(name=name, value=value):
                    section, key = name.split('.')
                    self.fails(f'[{section}]\n{key} = {value}\n', name)

    def test_true_is_not_a_number(self):
        self.fails('[requests]\nconnect_timeout = true\n', 'requests.connect_timeout')
        self.fails('[requests]\nread_tries = true\n', 'requests.read_tries')

    def test_a_decimal_is_not_accepted_where_the_default_is_whole(self):
        self.fails('[requests]\nread_tries = 2.5\n', 'requests.read_tries')
        self.fails('[files]\nchunk_size = 2048.5\n', 'files.chunk_size')

    def test_toml_that_cannot_be_read_is_an_error_with_the_file_and_the_line(self):
        path, message = self.fails('[upload]\nmax_tries = 3\n[upload\n', 'line 3')
        self.assertIn(path, message)

    def test_an_unknown_section_is_an_error_with_the_nearest_name(self):
        self.fails('[uploads]\nmax_tries = 3\n', 'uploads', 'upload')

    def test_an_unknown_option_is_an_error_with_the_nearest_name(self):
        self.fails('[upload]\nmax_trys = 3\n', 'upload.max_trys', 'upload.max_tries')

    def test_an_unknown_option_with_no_near_name_is_an_error(self):
        self.fails('[upload]\nqqqqqqqqqq = 3\n', 'upload.qqqqqqqqqq')

    def test_a_section_that_is_a_value_is_an_error(self):
        self.fails('upload = 3\n', 'upload')

    def test_an_option_out_of_its_section_is_an_error(self):
        self.fails('max_tries = 3\n', 'max_tries')
        self.fails('[files]\n[upload]\nchunk_size = 2048\n', 'chunk_size')

    def test_an_option_of_another_section_is_an_error(self):
        self.fails('[files]\nmax_tries = 3\n', 'files.max_tries')

    def test_a_file_that_is_not_text_is_an_error_with_the_file(self):
        path = self.write('')
        with open(path, 'wb') as handle:
            handle.write(b'\xff\xfe\x00\x00 not toml')
        with self.assertRaises(ValueError) as caught:
            self.settings.configure(path)
        self.assertIn(path, str(caught.exception))

    def test_nothing_of_a_wrong_file_is_used(self):
        good = self.use('[upload]\nmax_tries = 4\n')
        path, _ = self.fails('[requests]\nread_tries = 3\n[files]\nchunk_size = 5\n', 'chunk_size')
        self.assertNotEqual(self.settings.get('requests.read_tries'), 3)
        self.assertNotEqual(self.settings.source('requests.read_tries'), path)
        self.assertNotEqual(self.settings.source('files.chunk_size'), path)
        self.assertIn(self.settings.source('upload.max_tries'), (good, 'default'))

    def test_a_wrong_file_of_the_user_is_found_by_configure_none(self):
        path = self.write_user_file('[upload]\nmax_tries = 0\n')
        with self.assertRaises(ValueError) as caught:
            self.settings.configure(None)
        self.assertIn(path, str(caught.exception))
        self.assertIn('upload.max_tries', str(caught.exception))

    def test_a_wrong_zen_config_is_found_by_configure_none(self):
        path = self.write('[upload]\nmax_tries = 0\n', 'other.toml')
        os.environ['ZEN_CONFIG'] = path
        with self.assertRaises(ValueError) as caught:
            self.settings.configure(None)
        self.assertIn(path, str(caught.exception))


class DelayTest(SettingsTest):
    def test_min_delay_above_max_delay_in_the_file_is_an_error(self):
        self.fails('[upload]\nmin_delay = 30\nmax_delay = 20\n', 'upload.min_delay')

    def test_min_delay_above_the_default_max_delay_is_an_error(self):
        self.fails('[upload]\nmin_delay = 100\n', 'upload.min_delay', 'upload.max_delay')

    def test_max_delay_under_the_default_min_delay_is_an_error(self):
        self.fails('[upload]\nmax_delay = 5\n', 'upload.max_delay', 'upload.min_delay')

    def test_equal_delays_are_accepted(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        self.assertEqual(self.settings.get('upload.min_delay'), 7)
        self.assertEqual(self.settings.get('upload.max_delay'), 7)

    def test_both_delays_can_be_under_the_defaults(self):
        self.use('[upload]\nmin_delay = 1\nmax_delay = 2\n')
        self.assertEqual(self.settings.get('upload.max_delay'), 2)

    def test_both_delays_can_be_above_the_defaults(self):
        self.use('[upload]\nmin_delay = 100\nmax_delay = 200\n')
        self.assertEqual(self.settings.get('upload.min_delay'), 100)


class TokenTest(SettingsTest):
    def refused(self, text):
        path, message = self.fails(text, 'argument')
        self.assertNotIn(FAKE, message)
        return path

    def test_a_token_at_the_top_is_refused_and_its_value_is_not_in_the_text(self):
        self.refused(f'token = "{FAKE}"\n')

    def test_a_token_in_a_known_section_is_refused(self):
        self.refused(f'[upload]\ntoken = "{FAKE}"\n')

    def test_a_name_with_token_in_it_is_refused(self):
        self.refused(f'[requests]\naccess_token = "{FAKE}"\n')

    def test_a_password_is_refused(self):
        self.refused(f'[files]\npassword = "{FAKE}"\n')

    def test_a_secret_is_refused(self):
        self.refused(f'client_secret = "{FAKE}"\n')

    def test_a_token_in_an_unknown_section_is_refused_at_any_depth(self):
        self.refused(f'[a.b.c]\ntoken = "{FAKE}"\n')

    def test_a_token_in_an_inline_table_is_refused(self):
        self.refused(f'x = {{ deep = {{ my_token = "{FAKE}" }} }}\n')

    def test_a_token_in_a_list_of_tables_is_refused(self):
        self.refused(f'[[services]]\nname = "a"\nsecret = "{FAKE}"\n')

    def test_a_refused_file_gives_nothing(self):
        self.use('[upload]\nmax_tries = 4\n')
        self.refused(f'[requests]\nread_tries = 3\n[files]\ntoken = "{FAKE}"\n')
        self.assertNotEqual(self.settings.get('requests.read_tries'), 3)

    def test_the_value_is_not_in_the_text_when_it_is_not_a_string(self):
        path, message = self.fails('token = 123456789\n', 'argument')
        self.assertNotIn('123456789', message)


class LogLevelTest(SettingsTest):
    def test_the_level_of_the_file_is_applied_when_it_is_read(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.WARNING)
        self.use('[log]\nlevel = "DEBUG"\n')
        self.assertEqual(logger.level, logging.DEBUG)
        self.assertEqual(self.settings.get('log.level'), 'DEBUG')
        self.assertEqual(self.settings.source('log.level') != 'default', True)

    def test_each_level_is_applied(self):
        logger = logging.getLogger('zen')
        for name in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
            with self.subTest(name):
                self.use(f'[log]\nlevel = "{name}"\n')
                self.assertEqual(logger.level, getattr(logging, name))

    def test_a_file_with_no_level_leaves_the_logger_as_it_is(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.ERROR)
        self.use('[upload]\nmax_tries = 4\n')
        self.assertEqual(logger.level, logging.ERROR)

    def test_no_file_leaves_the_logger_as_it_is(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.ERROR)
        self.settings.configure(None)
        self.assertEqual(logger.level, logging.ERROR)

    def test_the_level_of_a_refused_file_is_not_applied(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.ERROR)
        self.fails('[log]\nlevel = "DEBUG"\n[upload]\nmax_tries = 0\n', 'upload.max_tries')
        self.assertEqual(logger.level, logging.ERROR)

    def test_the_level_of_the_file_of_the_user_is_applied(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.ERROR)
        self.write_user_file('[log]\nlevel = "DEBUG"\n')
        self.settings.configure(None)
        self.assertEqual(logger.level, logging.DEBUG)

    def test_the_level_before_comes_back_when_the_file_goes_away(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.ERROR)
        self.use('[log]\nlevel = "DEBUG"\n')
        self.use('[log]\nlevel = "WARNING"\n', 'other.toml')
        self.settings.configure(None)
        self.assertEqual(logger.level, logging.ERROR)

    def test_a_level_set_in_the_script_between_two_files_stays(self):
        logger = logging.getLogger('zen')
        logger.setLevel(logging.ERROR)
        self.use('[log]\nlevel = "DEBUG"\n')
        logger.setLevel(logging.CRITICAL)
        self.use('[upload]\nmax_tries = 4\n', 'other.toml')
        self.assertEqual(logger.level, logging.CRITICAL)

    def test_a_level_set_in_the_script_stays_at_the_first_use(self):
        path = self.write_user_file('[log]\nlevel = "DEBUG"\n')
        code = (
            'import logging, zen\n'
            '{}'
            'zen.settings.get("upload.max_tries")\n'
            'print(logging.getLogger("zen").level)\n'
        )
        for line, level in (
            ('', 10),
            ('logging.getLogger("zen").setLevel(50)\n', 50),
            ('logging.getLogger("zen").setLevel(0)\n', 10),
        ):
            with self.subTest(path=path, level=level):
                result = self.run_python('-c', code.format(line))
                self.assertEqual((result.stdout.strip(), result.stderr), (str(level), ''))


class OddPlacesTest(SettingsTest):
    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'it needs a folder that refuses')
    def test_a_folder_of_the_user_that_cannot_be_opened_is_no_file(self):
        os.chmod(self.xdg, 0)
        self.addCleanup(os.chmod, self.xdg, 0o755)
        self.settings.configure(None)
        self.assertEqual(self.settings.source('upload.max_tries'), 'default')

    def test_a_file_in_the_place_of_the_folder_of_the_user_is_no_file(self):
        os.environ['XDG_CONFIG_HOME'] = self.write('x', 'plain')
        self.settings.configure(None)
        self.assertEqual(self.settings.source('upload.max_tries'), 'default')

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'it needs a file that refuses')
    def test_a_file_that_a_person_named_and_cannot_be_read_is_an_error(self):
        path = self.write('[upload]\nmax_tries = 4\n', 'named.toml')
        os.chmod(path, 0)
        with self.assertRaisesRegex(ValueError, 'named.toml'):
            self.settings.configure(path)
        os.environ['ZEN_CONFIG'] = path
        with self.assertRaisesRegex(ValueError, 'named.toml'):
            self.settings.configure(None)

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'it needs a file that refuses')
    def test_the_file_of_the_user_that_is_there_and_cannot_be_read_is_an_error(self):
        path = self.write_user_file('[upload]\nmax_tries = 4\n')
        os.chmod(path, 0)
        with self.assertRaises(ValueError) as caught:
            self.settings.configure(None)
        self.assertIn(path, str(caught.exception))

    @unittest.skipIf(os.name == 'nt', 'it needs a link')
    def test_a_fault_of_the_place_is_not_no_file(self):
        path = self.user_file_path()
        os.makedirs(os.path.dirname(path))
        os.symlink(path, path)
        with self.assertRaises(ValueError) as caught:
            self.settings.configure(None)
        self.assertIn(path, str(caught.exception))

    def test_the_home_sign_is_the_home_folder_in_a_path_given_to_create(self):
        made = self.settings.create(os.path.join('~', 'given.toml'))
        self.assertEqual(made, os.path.join(self.home, 'given.toml'))

    def test_the_home_sign_is_the_home_folder(self):
        with open(os.path.join(self.home, 'mine.toml'), 'w', encoding='utf-8') as handle:
            handle.write('[upload]\nmax_tries = 4\n')
        self.settings.configure(os.path.join('~', 'mine.toml'))
        self.assertEqual(self.settings.get('upload.max_tries'), 4)
        os.environ['ZEN_CONFIG'] = os.path.join('~', 'mine.toml')
        self.assertEqual(self.settings.user_file(), os.path.join(self.home, 'mine.toml'))
        os.environ['ZEN_CONFIG'] = os.path.join('~', 'new', 'made.toml')
        made = self.settings.create()
        self.assertEqual(made, os.path.join(self.home, 'new', 'made.toml'))
        self.assertTrue(os.path.isfile(made))

    def test_zen_is_imported_from_a_zip(self):
        path = os.path.join(self.tmp, 'zen.zip')
        with zipfile.ZipFile(path, 'w') as archive:
            for file in (ROOT / 'zen').iterdir():
                if file.is_file():
                    archive.write(file, f'zen/{file.name}')
        made = os.path.join(self.tmp, 'made.toml')
        code = (
            'import zen\n'
            'print(".zip" in zen.__file__, zen.settings.get("upload.max_tries"))\n'
            f'zen.settings.create({made!r})\n'
        )
        result = subprocess.run(
            [sys.executable, '-c', code],
            cwd=self.tmp,
            env={**os.environ, 'PYTHONPATH': path},
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual((result.stdout.strip(), result.stderr), ('True 15', ''))
        self.assertIn('# max_tries = 15', Path(made).read_text(encoding='utf-8'))

    def test_odd_files_are_refused_with_their_path(self):
        self.fails('[upload]\nmax_tries = ' + '9' * 5000 + '\n', 'TOML')
        self.fails('a = ' + '[' * 100000 + '\n', 'TOML')
        self.fails('[files]\ntemp_folder = 0x' + 'f' * 9000 + '\n', 'files.temp_folder')


class CreateTest(SettingsTest):
    def made(self):
        path = os.path.join(self.tmp, 'new', 'deep', 'config.toml')
        self.assertEqual(self.settings.create(path), path)
        return path

    def test_create_writes_the_file_and_gives_its_path_and_makes_the_folders(self):
        path = self.made()
        self.assertTrue(os.path.isfile(path))

    def test_create_with_no_argument_makes_the_file_of_the_user(self):
        path = self.settings.create()
        self.assertEqual(path, self.settings.user_file())
        self.assertEqual(Path(path), Path(self.xdg) / 'zen' / 'config.toml')
        self.assertTrue(os.path.isfile(path))

    def test_create_with_no_argument_makes_the_file_that_zen_config_names(self):
        wanted = os.path.join(self.tmp, 'elsewhere', 'mine.toml')
        os.environ['ZEN_CONFIG'] = wanted
        self.assertEqual(self.settings.create(), wanted)
        self.assertTrue(os.path.isfile(wanted))

    def test_the_file_made_changes_nothing_as_it_is(self):
        data = tomllib.loads(Path(self.made()).read_text(encoding='utf-8'))
        for section, table in data.items():
            self.assertEqual(table, {}, section)
        self.settings.configure(self.made_again())
        for name, default, _ in OPTIONS:
            with self.subTest(name):
                self.assertEqual(self.settings.get(name), default)
                self.assertEqual(self.settings.source(name), 'default')

    def made_again(self):
        path = os.path.join(self.tmp, 'again', 'config.toml')
        self.settings.create(path)
        return path

    def test_the_file_made_has_the_sections_and_each_option_once_as_a_comment(self):
        text = Path(self.made()).read_text(encoding='utf-8')
        lines = text.splitlines()
        for section in {name.split('.')[0] for name in DEFAULTS}:
            self.assertIn(f'[{section}]', lines)
        for name, _, _ in OPTIONS:
            key = name.split('.')[1]
            found = [line for line in lines if re.match(rf'^#\s*{key}\s*=\s*\S', line)]
            self.assertEqual(len(found), 1, name)

    def test_the_file_made_keeps_the_comments_of_the_defaults(self):
        defaults = Path(zen.__file__).with_name('defaults.toml').read_text(encoding='utf-8')
        made = Path(self.made()).read_text(encoding='utf-8').splitlines()
        explaining = [
            line
            for line in defaults.splitlines()
            if line.startswith('#') and not re.match(r'^#\s*\w+\s*=', line)
        ]
        self.assertTrue(explaining)
        for line in explaining:
            self.assertIn(line, made)

    def test_each_option_works_when_its_comment_mark_is_taken_away(self):
        text = Path(self.made()).read_text(encoding='utf-8')
        for name, default, _ in OPTIONS:
            with self.subTest(name):
                key = name.split('.')[1]
                changed, count = re.subn(
                    rf'^#[ \t]?({key}[ \t]*=)', r'\1', text, count=1, flags=re.MULTILINE
                )
                self.assertEqual(count, 1)
                path = self.write(changed, 'taken-away.toml')
                self.settings.configure(path)
                self.assertEqual(self.settings.get(name), default)
                self.assertEqual(self.settings.source(name), path)

    def test_all_the_comment_marks_taken_away_at_once_work(self):
        text = Path(self.made()).read_text(encoding='utf-8')
        for name, _, _ in OPTIONS:
            key = name.split('.')[1]
            text = re.sub(rf'^#[ \t]?({key}[ \t]*=)', r'\1', text, count=1, flags=re.MULTILINE)
        self.settings.configure(self.write(text, 'all.toml'))
        for name, default, _ in OPTIONS:
            self.assertEqual(self.settings.get(name), default)

    def test_a_file_that_exists_stays(self):
        path = self.write('[upload]\nmax_tries = 4\n')
        with self.assertRaises(FileExistsError):
            self.settings.create(path)
        with open(path, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '[upload]\nmax_tries = 4\n')

    def test_the_file_of_the_user_that_exists_stays(self):
        path = self.write_user_file('# mine\n')
        with self.assertRaises(FileExistsError):
            self.settings.create()
        with open(path, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '# mine\n')

    def test_create_twice_keeps_the_first_file(self):
        path = self.made()
        before = Path(path).read_bytes()
        with self.assertRaises(FileExistsError):
            self.settings.create(path)
        self.assertEqual(Path(path).read_bytes(), before)

    def test_create_writes_nothing_in_the_home(self):
        self.made()
        self.assertEqual(os.listdir(self.home), [])
        self.assertEqual(os.listdir(self.xdg), [])


class GuideTest(SettingsTest):
    def test_the_guide_has_each_option_with_its_default(self):
        guide = Path(__file__).resolve().parents[1] / 'docs' / 'settings.md'
        rows = re.findall(
            r'^\| `([a-z_]+\.[a-z_]+)` \| `?([^`|]+?)`? \|', guide.read_text('utf-8'), re.M
        )
        self.assertEqual(dict(rows), {name: toml_value(DEFAULTS[name]) for name in DEFAULTS})


class MainTest(SettingsTest):
    def expected_default_lines(self):
        return {f'{name} = {toml_value(default)}  (default)' for name, default, _ in OPTIONS}

    def test_main_prints_one_line_for_each_option(self):
        code, lines = self.lines_of_main()
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), len(OPTIONS))
        self.assertEqual(set(lines), self.expected_default_lines())

    def test_main_prints_the_source_of_a_value_and_the_value_as_in_toml(self):
        path = self.write_user_file(
            '[requests]\nread_timeout = 2.5\n[files]\ntemp_folder = "x y"\n'
        )
        self.settings.configure(None)
        code, lines = self.lines_of_main()
        self.assertEqual(code, 0)
        self.assertIn(f'requests.read_timeout = 2.5  ({path})', lines)
        self.assertIn(f'files.temp_folder = "x y"  ({path})', lines)
        self.assertIn('upload.max_tries = 15  (default)', lines)
        self.assertEqual(len(lines), len(OPTIONS))

    def test_main_create_makes_the_file_prints_its_path_and_gives_0(self):
        path = os.path.join(self.tmp, 'made', 'config.toml')
        os.environ['ZEN_CONFIG'] = path
        code, lines = self.lines_of_main(['--create'])
        self.assertEqual(code, 0)
        self.assertEqual([line.strip() for line in lines], [path])
        self.assertTrue(os.path.isfile(path))

    def test_main_create_with_a_file_that_exists_gives_1_and_leaves_it(self):
        path = self.write('# mine\n')
        os.environ['ZEN_CONFIG'] = path
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code, lines = self.lines_of_main(['--create'])
        self.assertEqual(code, 1)
        self.assertIn(path, errors.getvalue())
        self.assertNotIn('Traceback', errors.getvalue())
        self.assertEqual(Path(path).read_text(encoding='utf-8'), '# mine\n')

    def command(self, *arguments, env=None):
        return self.run_python('-m', 'zen', 'settings', *arguments, env=env)

    def test_the_command_shows_the_same_values_as_the_package(self):
        path = self.write('[upload]\nmax_tries = 4\n[files]\ntemp_folder = "z"\n', 'shown.toml')
        os.environ['ZEN_CONFIG'] = path
        self.settings.configure(None)
        _, wanted = self.lines_of_main()
        result = self.command()
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(result.stdout.splitlines(), wanted)
        self.assertIn(f'upload.max_tries = 4  ({path})', wanted)

    def test_another_command_tells_how_to_use_it(self):
        for arguments in ((), ('other',), ('settings', '--wrong')):
            with self.subTest(arguments=arguments):
                result = self.run_python('-m', 'zen', *arguments)
                self.assertEqual((result.returncode, result.stdout), (2, ''))
                self.assertIn('settings', result.stderr)
                self.assertNotIn('Traceback', result.stderr)

    def test_a_configure_that_failed_leaves_the_settings_before_it(self):
        self.settings.configure(self.write('[upload]\nmax_tries = 4\n', 'good.toml'))
        with self.assertRaises(ValueError):
            self.settings.configure(self.write('[upload]\nmax_tries = 0\n', 'bad.toml'))
        self.assertEqual(self.settings.get('upload.max_tries'), 4)

    def test_the_case_of_a_level_and_of_a_token_makes_no_difference(self):
        self.settings.configure(self.write('[log]\nlevel = "warning"\n', 'level.toml'))
        self.assertEqual(self.settings.get('log.level'), 'WARNING')
        with self.assertRaisesRegex(ValueError, 'argument'):
            self.settings.configure(self.write(f'[upload]\nToken = "{FAKE}"\n', 'upper.toml'))

    def test_the_command_with_no_file_shows_the_defaults(self):
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(result.stdout.splitlines()), self.expected_default_lines())

    def test_the_command_create_makes_the_file_and_the_next_one_gives_1(self):
        path = os.path.join(self.tmp, 'made', 'sub', 'config.toml')
        result = self.command('--create', env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), path)
        before = Path(path).read_bytes()
        again = self.command('--create', env={'ZEN_CONFIG': path})
        self.assertEqual(again.returncode, 1)
        self.assertIn(path, again.stderr)
        self.assertNotIn('Traceback', again.stderr)
        self.assertEqual(Path(path).read_bytes(), before)

    def test_the_command_create_with_no_zen_config_uses_the_folder_of_the_user(self):
        result = self.command('--create')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.isfile(self.user_file_path()))
        self.assertEqual(os.listdir(self.home), [])

    def test_the_command_with_a_wrong_file_gives_1_and_no_traceback(self):
        path = self.write('[upload]\nmax_tries = 0\n', 'wrong.toml')
        result = self.command(env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 1)
        self.assertIn(path, result.stderr)
        self.assertIn('upload.max_tries', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertEqual(result.stdout.strip(), '')

    def test_the_command_with_a_token_gives_1_and_does_not_show_it(self):
        path = self.write(f'[upload]\ntoken = "{FAKE}"\n', 'token.toml')
        result = self.command(env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('Traceback', result.stderr)
        self.assertNotIn(FAKE, result.stderr + result.stdout)

    def test_the_command_with_a_missing_zen_config_file_gives_1_and_names_it(self):
        path = os.path.join(self.tmp, 'missing.toml')
        result = self.command(env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 1)
        self.assertIn('ZEN_CONFIG', result.stderr)
        self.assertIn(path, result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_main_with_a_wrong_file_gives_1_and_no_traceback(self):
        path = self.write('[upload]\nmax_tries = 0\n', 'wrong.toml')
        os.environ['ZEN_CONFIG'] = path
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            try:
                self.settings.configure(None)
            except ValueError:
                pass
            code, _ = self.lines_of_main()
        self.assertEqual(code, 1)
        self.assertIn(path, errors.getvalue())
        self.assertNotIn('Traceback', errors.getvalue())


class ImportTest(SettingsTest):
    def test_import_zen_with_a_broken_file_is_right(self):
        path = self.write('[upload\nmax_tries = = 3\n', 'broken.toml')
        result = self.run_python('-c', 'import zen', env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_import_zen_with_a_missing_zen_config_file_is_right(self):
        path = os.path.join(self.tmp, 'missing.toml')
        result = self.run_python('-c', 'import zen', env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_broken_file_is_an_error_at_the_first_get(self):
        path = self.write('[upload\nmax_tries = = 3\n', 'broken.toml')
        code = (
            'import zen, zen.settings as s\n'
            'try:\n'
            '    s.get("upload.max_tries")\n'
            'except ValueError as error:\n'
            '    print("ValueError", error)\n'
        )
        result = self.run_python('-c', code, env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ValueError', result.stdout)
        self.assertIn(path, result.stdout)

    def test_the_file_is_read_at_the_first_get_and_only_once(self):
        path = os.path.join(self.tmp, 'late.toml')
        code = (
            'import os\n'
            'import zen, zen.settings as s\n'
            'path = os.environ["ZEN_CONFIG"]\n'
            'with open(path, "w") as handle:\n'
            '    handle.write("[upload]\\nmax_tries = 7\\n")\n'
            'first = s.get("upload.max_tries")\n'
            'with open(path, "w") as handle:\n'
            '    handle.write("[upload]\\nmax_tries = 9\\n")\n'
            'print(first, s.get("upload.max_tries"), s.source("upload.max_tries") == path)\n'
        )
        result = self.run_python('-c', code, env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ['7', '7', 'True'])

    def test_the_log_level_is_not_applied_at_the_import(self):
        path = self.write('[log]\nlevel = "DEBUG"\n', 'level.toml')
        code = 'import logging, zen\nprint(logging.getLogger("zen").level)\n'
        result = self.run_python('-c', code, env={'ZEN_CONFIG': path})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(logging.INFO))

    def test_settings_imports_no_other_module_of_zen(self):
        code = (
            'import sys\n'
            'sys.modules["zen"] = type(sys)("zen")\n'
            'sys.modules["zen"].__path__ = ["zen"]\n'
            'import importlib\n'
            'importlib.import_module("zen.settings")\n'
            'others = [n for n in sys.modules if n.startswith("zen.") and n != "zen.settings"]\n'
            'print(sorted(others))\n'
        )
        result = self.run_python('-c', code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '[]')


if __name__ == '__main__':
    unittest.main()
