# Contributing

Thank you for helping.

## Report a problem

Open an [issue](https://github.com/Open-Earth-Monitor/zen/issues) with:

- the version of zen
- what you ran, and the message it printed
- your Python version and your system

Never paste a token.

## Propose a change

1. Fork the [repository](https://github.com/Open-Earth-Monitor/zen) and clone your fork.
2. Change the code, and add a test for it.
3. Run the tests.
4. Open a pull request. Keep it small.

When your change is accepted, it goes out in a release. The version is changed by the maintainer, not by the contributor.

## The tests

```bash
pip install -e '.[test]'
python -m pytest
```

On Python 3.10, add `--ignore=tests/prumo`. The tests use a small local service (`tests/fake_service.py`). They need no network and no token. The examples of the README, the guides, the notebooks and the docstrings run in the tests too: `tests/examples.py` says how to write one.

## The documentation

The API pages are made with Sphinx from `sphinx/`:

```bash
pip install sphinx
make html
```

The result is in `sphinx/_build/html`. The guides in `docs/*.md` are written by hand.

The maintainer publishes the pages with `deploy.sh`, which makes a commit. A contributor does not run it.

## Code rules

- Python 3.10 or later, with [type hints](https://docs.python.org/3/library/typing.html).
- [ruff](https://docs.astral.sh/ruff/) with the settings of `pyproject.toml`; the line length is 100. ruff runs in the tests on Python 3.11 and later.

## Commit messages

```text
<type>: <description>
```

The type is one of:

- **build**: the build system or the dependencies
- **ci**: the CI configuration and scripts
- **docs**: documentation only
- **feat**: a new feature
- **fix**: a bug fix
- **perf**: a change that makes the code faster
- **refactor**: a change that neither fixes a bug nor adds a feature
- **style**: a change that does not affect the meaning of the code, such as white space
- **test**: adding or correcting tests

Based on [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/).
