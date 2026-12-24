#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
FUZZER_DIR="${REPO_ROOT}/tests/autonomous_fuzzer"
VENV_DIR="${FUZZER_DIR}/.venv"

echo "============================================================================"
echo "AIDB LLM-Driven E2E Test Harness (5-Dialect Enterprise Runner)"
echo "============================================================================"

if [ ! -x "${VENV_DIR}/bin/python" ]; then
    echo "[Setup] Creating Python virtual environment in ${VENV_DIR}..."
    python3 -m venv "${VENV_DIR}"
    echo "[Setup] Installing fuzzer dependencies..."
    "${VENV_DIR}/bin/pip" install --upgrade pip
    "${VENV_DIR}/bin/pip" install -r "${FUZZER_DIR}/requirements.txt"
fi

cd "${REPO_ROOT}"
exec "${VENV_DIR}/bin/python" -m tests.autonomous_fuzzer.runner "$@"