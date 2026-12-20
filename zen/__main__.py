"""The command line of zen: ``python -m zen settings``."""

import sys

from .settings import main

if __name__ == '__main__':
    if sys.argv[1:2] == ['settings']:
        raise SystemExit(main(sys.argv[2:]))
    print('usage: python -m zen settings [--create]', file=sys.stderr)
    raise SystemExit(2)
