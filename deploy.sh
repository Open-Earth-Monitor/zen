#!/bin/bash
# Builds the documentation and puts it in docs/. The guides in docs/*.md are written by hand and stay.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p docs
pip install -e .
make clean
make html
find docs -mindepth 1 -maxdepth 1 ! -name '*.md' -exec rm -fr {} +
cp -r sphinx/_build/html/* docs/
touch docs/.nojekyll
git add docs
git commit -m "docs: update deployed documentation" -- docs
