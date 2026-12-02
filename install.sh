#!/usr/bin/env bash
# One-command install: clone (or update) into ~/.claude/skills, install deps, run the health check.
#   curl -fsSL https://raw.githubusercontent.com/googlarz/finance-assistant/main/install.sh | bash
set -euo pipefail

DEST="${FINANCE_ASSISTANT_DIR:-$HOME/.claude/skills/finance-assistant}"
REPO="${FINANCE_ASSISTANT_REPO:-https://github.com/googlarz/finance-assistant.git}"

command -v git >/dev/null || { echo "git is required" >&2; exit 1; }
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
  || { echo "Python 3.9+ is required (found: $("$PY" --version 2>&1))" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || echo "Note: $("$PY" --version 2>&1) is fine for the skill; the optional MCP server needs Python 3.10+."

if [ -d "$DEST/.git" ]; then
  echo "Updating $DEST"
  git -C "$DEST" pull --ff-only
  git -C "$DEST" submodule update --init --recursive
else
  echo "Installing to $DEST"
  mkdir -p "$(dirname "$DEST")"
  git clone --recurse-submodules "$REPO" "$DEST"
fi

if [ -z "$(ls -A "$DEST/locales" 2>/dev/null)" ]; then
  echo "Warning: locales/ is empty. Run: git -C \"$DEST\" submodule update --init" >&2
fi

# Own virtualenv: works where system Python refuses pip (externally-managed-environment).
VENV="$DEST/.venv"
VPY="$VENV/bin/python"
CREATED_VENV=0
if ! "$VPY" -m pip --version >/dev/null 2>&1; then
  CREATED_VENV=1
  "$PY" -m venv --clear "$VENV" \
    || { rm -rf "$VENV"; echo "Could not create a virtualenv (on Debian/Ubuntu: apt install python3-venv)" >&2; exit 1; }
fi
if ! "$VPY" -m pip install --quiet -r "$DEST/requirements.txt"; then
  # a half-installed venv would be picked up by skill.py and fail confusingly
  [ "$CREATED_VENV" = 1 ] && rm -rf "$VENV"
  echo "Installing dependencies failed; check your network and re-run." >&2
  exit 1
fi
echo
"$VPY" "$DEST/skill.py" --doctor || { echo "Doctor reported problems — see above." >&2; exit 1; }
echo
echo "Dependencies are in $VENV; 'python3 skill.py' switches to it automatically."
echo "Optional MCP server (Python 3.10+): \"$VPY\" -m pip install 'mcp>=2.0.0'  (then use $VPY as the MCP command)"
echo 'Windows: use WSL, or run natively with: py -3 skill.py --doctor (after: py -3 -m pip install -r requirements.txt)'
echo 'Done. Start a new Claude Code session and ask: "What is my financial health?"'
