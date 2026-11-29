#!/usr/bin/env bash
# Haalt de data-branch op in map $1 (standaard ./data). Bestaat de branch nog
# niet, dan wordt een lege map klaargezet; de eerste publicatie maakt hem aan.
set -euo pipefail
DIR="${1:-data}"
REPO="https://x-access-token:${TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
if git ls-remote --exit-code --heads "$REPO" data >/dev/null 2>&1; then
  git clone -q --depth 50 --branch data "$REPO" "$DIR"
else
  mkdir -p "$DIR"
  git -C "$DIR" init -q -b data
  git -C "$DIR" remote add origin "$REPO"
fi
