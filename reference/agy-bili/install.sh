#!/usr/bin/env sh
# One-line macOS / Linux installer for agy-bili (Google Antigravity plugin)
# Usage: curl -fsSL https://raw.githubusercontent.com/HFZL4444/agy-bili/main/install.sh | sh

set -eu

REPO_URL="https://github.com/HFZL4444/agy-bili.git"
INSTALL_DIR="${HOME}/.gemini/config/plugins/agy-bili"

if ! command -v git >/dev/null 2>&1; then
  echo "Error: git is required." >&2
  exit 1
fi

PY_BIN=""
for cand in python3.12 python3.11 python3.13 python3.10 python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
      PY_BIN="$(command -v "$cand")"
      break
    fi
  fi
done

if [ -z "$PY_BIN" ]; then
  echo "Error: Python 3.10+ is required." >&2
  exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Using Python: $PY_BIN"
git clone --depth 1 "$REPO_URL" "$TMP_DIR/agy-bili"
"$PY_BIN" "$TMP_DIR/agy-bili/scripts/install.py" install --python "$PY_BIN" --target "$INSTALL_DIR"

echo ""
echo "Done! Sign in once to unlock full subtitles & latest comments:"
echo "  $INSTALL_DIR/.venv/bin/agy-bili login"
