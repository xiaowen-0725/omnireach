#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SKILL_SRC="$REPO_ROOT/skills/omnireach"
BIN_SRC="$REPO_ROOT/bin/omnireach"

chmod +x "$BIN_SRC"

# 1. Symlink into ~/.agents/skills/omnireach (Antigravity / Codex / universal agent skills root)
mkdir -p "$HOME/.agents/skills"
ln -sfn "$SKILL_SRC" "$HOME/.agents/skills/omnireach"
echo "✅ Mounted Skill -> $HOME/.agents/skills/omnireach"

# 2. Also link into ~/.claude/skills/omnireach if Claude Code skills directory exists
if [ -d "$HOME/.claude" ]; then
  mkdir -p "$HOME/.claude/skills"
  ln -sfn "$SKILL_SRC" "$HOME/.claude/skills/omnireach"
  echo "✅ Mounted Skill -> $HOME/.claude/skills/omnireach"
fi

# 3. Also link CLI binary into ~/.local/bin/omnireach if ~/.local/bin exists
if [ -d "$HOME/.local/bin" ]; then
  ln -sfn "$BIN_SRC" "$HOME/.local/bin/omnireach"
  echo "✅ Linked CLI binary -> $HOME/.local/bin/omnireach"
fi

echo ""
echo "Running read-only readiness check:"
"$BIN_SRC" status
