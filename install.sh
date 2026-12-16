#!/usr/bin/env bash
set -euo pipefail

PLUGIN_NAME="agent-relay"
AGY_PLUGINS_ROOT="${HOME}/.gemini/config/plugins"
AGY_TARGET_DIR="${AGY_PLUGINS_ROOT}/${PLUGIN_NAME}"
CLAUDE_SKILLS_DIR="${HOME}/.claude/skills/${PLUGIN_NAME}"
AGENTS_SKILLS_DIR="${HOME}/.agents/skills/${PLUGIN_NAME}"
# Install paths from before the rename to agent-relay. An old copy and a new copy load as two plugins.
LEGACY_NAME="model-orchestrator"
LEGACY_TARGETS=(
  "${AGY_PLUGINS_ROOT}/${LEGACY_NAME}"
  "${HOME}/.claude/skills/${LEGACY_NAME}"
  "${HOME}/.agents/skills/${LEGACY_NAME}"
)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SOURCE_DIR="${SCRIPT_DIR}/skills/${PLUGIN_NAME}"

MODE="copy"
ALL_CLIS="false"

usage() {
  cat <<EOF
Install ${PLUGIN_NAME} into Antigravity (and optionally Claude Code + Codex CLI).

Usage:
  ./install.sh                    Copy plugin into Antigravity (${AGY_TARGET_DIR})
  ./install.sh --symlink          Symlink repo into Antigravity (for development)
  ./install.sh --all-clis         Also install the skill into ~/.claude/skills and ~/.agents/skills
                                  so Claude Code and Codex CLI can orchestrate outside Antigravity
  ./install.sh --symlink --all-clis
  ./install.sh --uninstall        Remove the plugin, the CLI skill links, and any model-orchestrator install
  ./install.sh --help             Show this help message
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
    --all-clis)
      ALL_CLIS="true"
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

remove_if_exists() {
  local target="$1"
  if [[ -L "${target}" || -d "${target}" ]]; then
    rm -rf "${target}"
    echo "Removed ${target}"
  fi
}

if [[ "${MODE}" == "uninstall" ]]; then
  remove_if_exists "${AGY_TARGET_DIR}"
  remove_if_exists "${CLAUDE_SKILLS_DIR}"
  remove_if_exists "${AGENTS_SKILLS_DIR}"
  for legacy in "${LEGACY_TARGETS[@]}"; do
    remove_if_exists "${legacy}"
  done
  exit 0
fi

mkdir -p "${AGY_PLUGINS_ROOT}"
if [[ -L "${AGY_TARGET_DIR}" || -e "${AGY_TARGET_DIR}" ]]; then
  echo "Replacing existing Antigravity installation at ${AGY_TARGET_DIR}"
  rm -rf "${AGY_TARGET_DIR}"
fi

if [[ "${MODE}" == "symlink" ]]; then
  ln -s "${SCRIPT_DIR}" "${AGY_TARGET_DIR}"
  echo "Symlinked ${AGY_TARGET_DIR} -> ${SCRIPT_DIR}"
else
  mkdir -p "${AGY_TARGET_DIR}"
  cp "${SCRIPT_DIR}/plugin.json" "${AGY_TARGET_DIR}/plugin.json"
  cp "${SCRIPT_DIR}/README.md" "${AGY_TARGET_DIR}/README.md"
  cp "${SCRIPT_DIR}/LICENSE" "${AGY_TARGET_DIR}/LICENSE"
  cp -R "${SCRIPT_DIR}/rules" "${AGY_TARGET_DIR}/rules"
  cp -R "${SCRIPT_DIR}/agents" "${AGY_TARGET_DIR}/agents"
  cp -R "${SCRIPT_DIR}/skills" "${AGY_TARGET_DIR}/skills"
  chmod +x "${AGY_TARGET_DIR}/skills/agent-relay/scripts/orchestrator_job.py"
  chmod +x "${AGY_TARGET_DIR}/skills/agent-relay/scripts/test_orchestrator_job.py"
  echo "Copied plugin files into ${AGY_TARGET_DIR}"
fi

if [[ "${ALL_CLIS}" == "true" ]]; then
  for target in "${CLAUDE_SKILLS_DIR}" "${AGENTS_SKILLS_DIR}"; do
    mkdir -p "$(dirname "${target}")"
    if [[ -L "${target}" || -e "${target}" ]]; then
      rm -rf "${target}"
    fi
    if [[ "${MODE}" == "symlink" ]]; then
      ln -s "${SKILL_SOURCE_DIR}" "${target}"
      echo "Symlinked ${target} -> ${SKILL_SOURCE_DIR}"
    else
      cp -R "${SKILL_SOURCE_DIR}" "${target}"
      chmod +x "${target}/scripts/orchestrator_job.py"
      chmod +x "${target}/scripts/test_orchestrator_job.py"
      echo "Copied skill into ${target}"
    fi
  done
fi

for legacy in "${LEGACY_TARGETS[@]}"; do
  if [[ -L "${legacy}" || -e "${legacy}" ]]; then
    echo "Warning: an install from before the rename is still at ${legacy}. Remove it, or run ./install.sh --uninstall and install again." >&2
  fi
done

echo "Done. Open Customizations / Plugins in Antigravity to verify Relay is enabled."
