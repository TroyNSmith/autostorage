#!/usr/bin/env bash
set -euo pipefail

# Prepare the ORCA output files of the examples for a commit: delete the files that Git
# ignores, and remove the host name and directories from the rest.
cd "$(dirname "$0")/.."

git clean -fdXq -- examples/*/
find examples/*/ -type f -name '*.out' -exec sed -i -E \
  -e 's|(\* Host name: +).*|\1<removed>|' \
  -e 's|(\* Working dir\.: +).*|\1<removed>|' \
  -e 's#/(home|Users)/[^[:space:]]*/#<removed>/#g' {} +
