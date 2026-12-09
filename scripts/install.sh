#!/usr/bin/env bash
set -euo pipefail

INSTALL_CLAUDE=0
for arg in "$@"; do
  case "$arg" in
    --claude) INSTALL_CLAUDE=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 1 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PYTHON_BIN="$(command -v python3 || command -v python || echo python3)"

copy_tree() {
  local dest="$1"
  mkdir -p "$dest"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude='.git' \
      --exclude='state' \
      --exclude='__pycache__' \
      --exclude='*.pyc' \
      --exclude='node_modules' \
      "$REPO_ROOT/" "$dest/"
  else
    rm -rf "$dest"
    mkdir -p "$dest"
    tar -C "$REPO_ROOT" \
      --exclude='.git' \
      --exclude='state' \
      --exclude='__pycache__' \
      --exclude='*.pyc' \
      --exclude='node_modules' \
      -cf - . | tar -C "$dest" -xf -
  fi
}

GEMINI_DEST="$HOME/.gemini/config/plugins/agent-babysitter"
copy_tree "$GEMINI_DEST"

"$PYTHON_BIN" - "$GEMINI_DEST/mcp_config.json" "$PYTHON_BIN" "$GEMINI_DEST/server/babysitter_mcp.py" <<'PY'
import json, sys
out_path, py_bin, srv_path = sys.argv[1:4]
cfg = {
    "mcpServers": {
        "agent-babysitter": {
            "command": py_bin,
            "args": [srv_path],
            "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
        }
    }
}
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, indent=2)
    fh.write("\n")
PY
echo "Installed Antigravity plugin to $GEMINI_DEST"

if [ "$INSTALL_CLAUDE" -eq 1 ]; then
  CLAUDE_DEST="$HOME/.claude/skills/agent-babysitter"
  copy_tree "$CLAUDE_DEST"
  "$PYTHON_BIN" - "$CLAUDE_DEST/.mcp.json" "$PYTHON_BIN" <<'PY'
import json, sys
out_path, py_bin = sys.argv[1:3]
cfg = {
    "mcpServers": {
        "agent-babysitter": {
            "command": py_bin,
            "args": ["${CLAUDE_PLUGIN_ROOT}/server/babysitter_mcp.py"],
            "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
        }
    }
}
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, indent=2)
    fh.write("\n")
PY
  echo "Installed Claude Code plugin to $CLAUDE_DEST"
fi
