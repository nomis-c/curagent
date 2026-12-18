#!/usr/bin/env bash
# Quick offline checks for GitHub Actions and local runs.
# Usage: bash .github/scripts/run-tests.sh <agentsync|syntax|gathering|product>
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root"

mode="${1:-}"
if [[ -z "$mode" ]]; then
  echo "usage: $0 agentsync|syntax|gathering|product" >&2
  exit 2
fi

if command -v python >/dev/null 2>&1; then
  PY=python
elif command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  echo "python is not installed" >&2
  exit 1
fi

install_pkgs() {
  if "$PY" -m pip --version >/dev/null 2>&1; then
    "$PY" -m pip install -q "$@"
  elif command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY" "$@"
  else
    echo "pip is not installed" >&2
    exit 1
  fi
}

offline() {
  # Stubbed tests use MockTransport and stay offline. A forgotten mock fails
  # immediately instead of calling Europe PMC, UniProt, or OLS.
  export HTTP_PROXY="http://127.0.0.1:9"
  export HTTPS_PROXY="http://127.0.0.1:9"
  export http_proxy="$HTTP_PROXY"
  export https_proxy="$HTTPS_PROXY"
  export ALL_PROXY="$HTTP_PROXY"
  export all_proxy="$HTTP_PROXY"
  export NO_PROXY=""
  export no_proxy=""
}

install_product() {
  install_pkgs pytest
  if [[ -f pyproject.toml ]]; then
    install_pkgs -e .
  fi
  install_pkgs "pydantic>=2" httpx pysbd
}

gathering_files() {
  local file
  for file in \
    tests/test_http.py \
    tests/test_search.py \
    tests/test_paper.py \
    tests/test_entities.py \
    tests/test_abbreviations.py \
    tests/test_pipeline.py \
    tests/test_literature.py \
    tests/test_lookups.py
  do
    [[ -f "$file" ]] && printf '%s\n' "$file"
  done
}

case "$mode" in
  agentsync)
    if [[ ! -f tools/agentsync/pyproject.toml ]]; then
      echo "agentsync is not in this checkout"
      exit 0
    fi
    install_pkgs pytest
    (
      cd tools/agentsync
      PYTHONPATH=. "$PY" -m pytest -q
    )
    ;;
  syntax)
    paths=()
    [[ -d curagent ]] && paths+=(curagent)
    [[ -d tools ]] && paths+=(tools)
    [[ -d tests ]] && paths+=(tests)
    [[ -f app.py ]] && paths+=(app.py)
    if [[ ${#paths[@]} -eq 0 ]]; then
      echo "no Python sources to compile"
      exit 0
    fi
    "$PY" -m compileall -q "${paths[@]}"
    ;;
  gathering)
    mapfile -t files < <(gathering_files)
    if [[ ${#files[@]} -eq 0 ]]; then
      echo "no data-gathering tests in this checkout"
      exit 0
    fi
    install_product
    offline
    "$PY" -m pytest -q "${files[@]}"
    ;;
  product)
    if [[ ! -d tests ]]; then
      echo "no product tests in this checkout"
      exit 0
    fi
    install_product
    offline
    "$PY" -m pytest -q tests
    ;;
  *)
    echo "unknown mode: $mode" >&2
    exit 2
    ;;
esac
