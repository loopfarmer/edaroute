#!/bin/sh
# Build Cypress (loopfarmer/Cypress, our fork) CPU-only, into third_party/Cypress/install, with the newest PyTorch
# its requirements allow (tested on 2.15; on macOS, 2.5's OpenMP runtime is too old for Homebrew's headers).
# Needs Homebrew's cmake boost bison flex libomp cairo on macOS, and uv. Run scripts/fetch_third_party.sh first.
set -eu
cd "$(dirname "$0")/.."
ROOT=$PWD
C=third_party/Cypress
[ -x .venv-cypress/bin/python ] || uv venv -q --python 3.11 .venv-cypress
uv pip install -q --upgrade --python .venv-cypress/bin/python -r $C/requirements.txt
mkdir -p $C/build
cd $C/build
cmake .. -DPYTHON_EXECUTABLE="$ROOT/.venv-cypress/bin/python" > ../cmake.log
make -j"$(sysctl -n hw.ncpu 2>/dev/null || nproc)" > ../make.log
make install > ../install.log
echo "built: $C/install"
