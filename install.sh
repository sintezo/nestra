#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SRC="$SCRIPT_DIR/skill"
SNIPPET_SRC="$SCRIPT_DIR/agents/AGENTS.snippet.md"

TARGET="all"
DRY_RUN=0
UNINSTALL=0
PATCH_AGENTS=1

usage() {
  cat <<'EOF'
Nestra installer — install or uninstall the Nestra skill, CLI bridges, and AGENTS.md routing block.

Usage:
  ./install.sh [options]

Options:
  --target <all|codex|antigravity>  Runtime target(s) to configure (default: all)
  --no-agents-md                    Install/remove only the skill & scripts; do not edit AGENTS.md
  --dry-run                         Print planned actions without modifying any files
  --uninstall                       Remove installed Nestra skill files and AGENTS.md block
  -h, --help                        Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      if [[ $# -lt 2 ]]; then
        echo "Error: --target requires a value (all|codex|antigravity)" >&2
        exit 2
      fi
      TARGET="$2"
      shift 2
      ;;
    --no-agents-md)
      PATCH_AGENTS=0
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$TARGET" in
  all|codex|antigravity) ;;
  *)
    echo "Error: invalid --target '$TARGET' (expected: all, codex, antigravity)" >&2
    exit 2
    ;;
esac

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required." >&2
  exit 1
fi

log() {
  printf '%s\n' "$*"
}

patch_agents_file() {
  local agents_file="$1"
  local mode="$2" # install or uninstall

  python3 - "$agents_file" "$SNIPPET_SRC" "$mode" "$DRY_RUN" <<'PY'
import datetime
import re
import shutil
import sys
from pathlib import Path

agents_path = Path(sys.argv[1])
snippet_path = Path(sys.argv[2])
mode = sys.argv[3]
dry_run = sys.argv[4] == "1"

START = "<!-- nestra:start -->"
END = "<!-- nestra:end -->"
BLOCK_RE = re.compile(re.escape(START) + r".*?" + re.escape(END), re.DOTALL)

snippet = snippet_path.read_text(encoding="utf-8").strip()

if mode == "install":
    if agents_path.exists():
        original = agents_path.read_text(encoding="utf-8")
        if BLOCK_RE.search(original):
            updated = BLOCK_RE.sub(lambda _: snippet, original, count=1)
            action = "update"
        else:
            stripped = original.rstrip()
            updated = (stripped + "\n\n" + snippet + "\n") if stripped else (snippet + "\n")
            action = "append"
        if updated == original:
            print(f"  [ok] {agents_path} already up to date")
            raise SystemExit(0)
        if dry_run:
            print(f"  [dry-run] would {action} Nestra block in {agents_path}")
            raise SystemExit(0)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = agents_path.with_name(f"{agents_path.name}.nestra-{ts}.bak")
        shutil.copy2(agents_path, backup)
        agents_path.write_text(updated, encoding="utf-8")
        print(f"  [ok] {action}d Nestra block in {agents_path} (backup: {backup.name})")
    else:
        if dry_run:
            print(f"  [dry-run] would create {agents_path}")
            raise SystemExit(0)
        agents_path.parent.mkdir(parents=True, exist_ok=True)
        agents_path.write_text(snippet + "\n", encoding="utf-8")
        print(f"  [ok] created {agents_path}")
else:
    if not agents_path.exists():
        print(f"  [skip] {agents_path} does not exist")
        raise SystemExit(0)
    original = agents_path.read_text(encoding="utf-8")
    if not BLOCK_RE.search(original):
        print(f"  [skip] no Nestra block found in {agents_path}")
        raise SystemExit(0)
    updated = BLOCK_RE.sub("", original)
    updated = re.sub(r"\n{3,}", "\n\n", updated).strip()
    updated = (updated + "\n") if updated else ""
    if dry_run:
        print(f"  [dry-run] would remove Nestra block from {agents_path}")
        raise SystemExit(0)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = agents_path.with_name(f"{agents_path.name}.nestra-{ts}.bak")
    shutil.copy2(agents_path, backup)
    agents_path.write_text(updated, encoding="utf-8")
    print(f"  [ok] removed Nestra block from {agents_path} (backup: {backup.name})")
PY
}

install_target() {
  local label="$1"
  local skill_dir="$2"
  local agents_file="$3"

  log ""
  log "==> Configuring $label"

  if [[ "$UNINSTALL" -eq 1 ]]; then
    if [[ -d "$skill_dir" ]]; then
      if [[ "$DRY_RUN" -eq 1 ]]; then
        log "  [dry-run] would remove $skill_dir"
      else
        rm -rf "$skill_dir"
        log "  [ok] removed $skill_dir"
      fi
    else
      log "  [skip] $skill_dir does not exist"
    fi

    if [[ "$PATCH_AGENTS" -eq 1 ]]; then
      patch_agents_file "$agents_file" "uninstall"
    fi
    return
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "  [dry-run] would install skill files to $skill_dir"
  else
    mkdir -p "$skill_dir/scripts"
    cp "$SKILL_SRC/SKILL.md" "$skill_dir/SKILL.md"
    cp "$SKILL_SRC/scripts/nestra_common.py" "$skill_dir/scripts/nestra_common.py"
    cp "$SKILL_SRC/scripts/run_neon.py" "$skill_dir/scripts/run_neon.py"
    cp "$SKILL_SRC/scripts/run_astra.py" "$skill_dir/scripts/run_astra.py"
    cp "$SKILL_SRC/scripts/calibrate.py" "$skill_dir/scripts/calibrate.py"
    cp "$SKILL_SRC/scripts/intent_fidelity.py" "$skill_dir/scripts/intent_fidelity.py"
    cp "$SKILL_SRC/scripts/verify_delivery.py" "$skill_dir/scripts/verify_delivery.py"
    cp "$SKILL_SRC/scripts/decision_eval.py" "$skill_dir/scripts/decision_eval.py"
    chmod +x \
      "$skill_dir/scripts/run_neon.py" \
      "$skill_dir/scripts/run_astra.py" \
      "$skill_dir/scripts/calibrate.py" \
      "$skill_dir/scripts/intent_fidelity.py" \
      "$skill_dir/scripts/verify_delivery.py" \
      "$skill_dir/scripts/decision_eval.py"
    log "  [ok] installed skill & scripts to $skill_dir"
  fi

  if [[ "$PATCH_AGENTS" -eq 1 ]]; then
    patch_agents_file "$agents_file" "install"
  fi
}

if [[ "$UNINSTALL" -eq 1 ]]; then
  log "Nestra uninstaller (target=$TARGET, dry_run=$DRY_RUN)"
else
  log "Nestra installer (target=$TARGET, dry_run=$DRY_RUN)"
fi

if [[ "$TARGET" == "all" || "$TARGET" == "codex" ]]; then
  install_target "Codex (~/.codex)" "$HOME/.codex/skills/nestra" "$HOME/.codex/AGENTS.md"
fi

if [[ "$TARGET" == "all" || "$TARGET" == "antigravity" ]]; then
  install_target "Antigravity / Gemini (~/.gemini/config)" "$HOME/.gemini/config/skills/nestra" "$HOME/.gemini/config/AGENTS.md"
fi

if [[ "$UNINSTALL" -eq 0 ]]; then
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log ""
    log "  [dry-run] would ensure calibration directory $HOME/.nestra exists"
  else
    mkdir -p "$HOME/.nestra"
  fi

  log ""
  log "==> Environment check"
  for bin in python3 codex agy; do
    if command -v "$bin" >/dev/null 2>&1; then
      log "  [ready] $bin -> $(command -v "$bin")"
    elif [[ -x "$HOME/.local/bin/$bin" ]]; then
      log "  [ready] $bin -> $HOME/.local/bin/$bin"
    else
      log "  [missing] $bin (not in PATH; optional unless using this CLI runtime)"
    fi
  done

  log ""
  log "Done! Start a new T3 Code, Codex, or Antigravity session to use Nestra."
  log "Tip: steer any prompt with a single word: auto | solo | challenge | negotiate | blind | split | astra | neon"
else
  log ""
  log "Uninstall complete. (Optional calibration log at ~/.nestra/log.jsonl was left untouched.)"
fi
