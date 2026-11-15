#!/bin/sh
# Fetch the projects edaroute builds on, at pinned commits, into third_party/ (which git ignores).
set -eu
cd "$(dirname "$0")/.."
mkdir -p third_party
# Cypress (NVlabs, Apache-2.0): GPU PCB placement on DREAMPlace, and its PCB benchmark suite. ISPD 2025.
CYPRESS_COMMIT=743b07c4e33dc52a00584d55d2e67f38f70957f5
if [ ! -d third_party/Cypress ]; then
  git clone --recursive https://github.com/NVlabs/Cypress.git third_party/Cypress
fi
git -C third_party/Cypress checkout --quiet "$CYPRESS_COMMIT"
git -C third_party/Cypress submodule update --init --recursive --quiet
echo "Cypress at $(git -C third_party/Cypress rev-parse --short HEAD)"
