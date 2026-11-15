#!/bin/sh
# Fetch the projects edaroute builds on, at pinned commits, into third_party/ (which git ignores).
set -eu
cd "$(dirname "$0")/.."
mkdir -p third_party
# Cypress (Apache-2.0): GPU PCB placement on DREAMPlace, and its PCB benchmark suite (ISPD 2025). Our fork of
# NVlabs/Cypress, which builds on PyTorch 2, Python 3.11+, NumPy 2 and macOS, with its CPU ops caught up to CUDA.
CYPRESS_COMMIT=a0e692acfb0eae96ad22df027b2c5070aad1d5b1
if [ ! -d third_party/Cypress ]; then
  git clone --recursive https://github.com/loopfarmer/Cypress.git third_party/Cypress
fi
git -C third_party/Cypress fetch --quiet origin
git -C third_party/Cypress checkout --quiet "$CYPRESS_COMMIT"
git -C third_party/Cypress submodule update --init --recursive --quiet
echo "Cypress at $(git -C third_party/Cypress rev-parse --short HEAD)"
