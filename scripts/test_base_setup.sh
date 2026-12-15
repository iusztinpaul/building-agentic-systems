#!/bin/bash
# Run the Quickstart of setup/README.md and the Chapter 2 pipeline in a fresh clone, as a reader would. Used by .github/workflows/setup.yml.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [ -e .env ]; then
  echo ".env already exists. Run this script only in a fresh clone."
  exit 1
fi

cp .env.example .env
make local-start
make memory-signup USER_IDENTIFIER=your-email@example.com
make check-setup

make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml" 2>&1 | tee pipeline.log
grep -q "succeeded=1 failed=0 items_failed=0" pipeline.log
