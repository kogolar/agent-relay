#!/usr/bin/env bash
set -euo pipefail

PLUGIN_NAME="model-orchestrator"
TARGET_ROOT="${HOME}/.gemini/config/plugins"
TARGET_DIR="${TARGET_ROOT}/${PLUGIN_NAME}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODE="copy"

usage() {
  cat <<EOF
Install ${PLUGIN_NAME} into Antigravity (${TARGET_DIR}).

Usage:
  ./install.sh              Copy plugin files into ${TARGET_DIR} (default)
  ./install.sh --symlink    Symlink this repository into ${TARGET_DIR} (for development)
  ./install.sh --uninstall  Remove ${TARGET_DIR}
  ./install.sh --help       Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --copy)
      MODE="copy"
      shift
      ;;
    --symlink)
      MODE="symlink"
      shift
      ;;
    --uninstall)
      MODE="uninstall"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "${MODE}" == "uninstall" ]]; then
  if [[ -L "${TARGET_DIR}" || -d "${TARGET_DIR}" ]]; then
    rm -rf "${TARGET_DIR}"
    echo "Removed ${TARGET_DIR}"
  else
    echo "Not installed: ${TARGET_DIR}"
  fi
  exit 0
fi

mkdir -p "${TARGET_ROOT}"

if [[ -L "${TARGET_DIR}" || -e "${TARGET_DIR}" ]]; then
  echo "Replacing existing installation at ${TARGET_DIR}"
  rm -rf "${TARGET_DIR}"
fi

if [[ "${MODE}" == "symlink" ]]; then
  ln -s "${SCRIPT_DIR}" "${TARGET_DIR}"
  echo "Symlinked ${TARGET_DIR} -> ${SCRIPT_DIR}"
else
  mkdir -p "${TARGET_DIR}"
  cp "${SCRIPT_DIR}/plugin.json" "${TARGET_DIR}/plugin.json"
  cp "${SCRIPT_DIR}/README.md" "${TARGET_DIR}/README.md"
  cp "${SCRIPT_DIR}/LICENSE" "${TARGET_DIR}/LICENSE"
  cp -R "${SCRIPT_DIR}/rules" "${TARGET_DIR}/rules"
  cp -R "${SCRIPT_DIR}/agents" "${TARGET_DIR}/agents"
  cp -R "${SCRIPT_DIR}/skills" "${TARGET_DIR}/skills"
  chmod +x "${TARGET_DIR}/skills/model-orchestrator/scripts/orchestrator_job.py"
  chmod +x "${TARGET_DIR}/skills/model-orchestrator/scripts/test_orchestrator_job.py"
  echo "Copied plugin files into ${TARGET_DIR}"
fi

echo "Next step: Open Customizations / Plugins in Antigravity to verify Model Orchestrator is enabled."
