"""The tests do not read the settings file of the person who runs them."""

import os
import tempfile

import pytest

import zen


@pytest.fixture(scope='session', autouse=True)
def no_settings_of_the_person():
    with tempfile.TemporaryDirectory() as folder:
        with pytest.MonkeyPatch.context() as patch:
            for name in ('XDG_CONFIG_HOME', 'APPDATA'):
                patch.setenv(name, os.path.join(folder, 'config'))
            patch.delenv('ZEN_CONFIG', raising=False)
            zen.configure(None)
            yield
