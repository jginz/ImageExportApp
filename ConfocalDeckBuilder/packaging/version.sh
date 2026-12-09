#!/usr/bin/env bash
# Prints the build version. On a tag like v2.1 -> "2.1"; otherwise "dev-<short sha>".
# With --numeric prints a dotted number for app metadata ("2.1", or "0.0.0" for dev builds).
set -euo pipefail
ref="${GITHUB_REF:-}"
sha="${GITHUB_SHA:-$(git rev-parse HEAD 2>/dev/null || echo 0000000)}"
if [[ "$ref" == refs/tags/v* ]]; then
  v="${ref#refs/tags/v}"
else
  v="dev-${sha:0:7}"
fi
if [[ "${1:-}" == "--numeric" ]]; then
  if [[ "$v" =~ ^[0-9]+(\.[0-9]+)*$ ]]; then echo "$v"; else echo "0.0.0"; fi
else
  echo "$v"
fi
