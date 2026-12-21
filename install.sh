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
    cp "$SKILL_SRC/scripts/nestra_auth.py" "$skill_dir/scripts/nestra_auth.py"
    cp "$SKILL_SRC/scripts/nestra_gateway.py" "$skill_dir/scripts/nestra_gateway.py"
    cp "$SKILL_SRC/scripts/nestra_project_setup.py" "$skill_dir/scripts/nestra_project_setup.py"
    cp "$SKILL_SRC/scripts/nestra_shared_folders.py" "$skill_dir/scripts/nestra_shared_folders.py"
    cp "$SKILL_SRC/scripts/nestra_secrets.py" "$skill_dir/scripts/nestra_secrets.py"
    cp "$SKILL_SRC/scripts/nestra_push.py" "$skill_dir/scripts/nestra_push.py"
    cp "$SKILL_SRC/scripts/nestra_qr.py" "$skill_dir/scripts/nestra_qr.py"
    cp "$SKILL_SRC/scripts/nestra_agent_tools.py" "$skill_dir/scripts/nestra_agent_tools.py"
    cp "$SKILL_SRC/scripts/nestra_revision.py" "$skill_dir/scripts/nestra_revision.py"
    cp "$SKILL_SRC/scripts/nestra_chat.py" "$skill_dir/scripts/nestra_chat.py"
    cp "$SKILL_SRC/scripts/nestra_computer.py" "$skill_dir/scripts/nestra_computer.py"
    cp "$SKILL_SRC/scripts/nestra_control.py" "$skill_dir/scripts/nestra_control.py"
    cp "$SKILL_SRC/scripts/nestra_commands.py" "$skill_dir/scripts/nestra_commands.py"
    cp "$SKILL_SRC/scripts/nestra_ax.py" "$skill_dir/scripts/nestra_ax.py"
    cp "$SKILL_SRC/scripts/nestra_ideas.py" "$skill_dir/scripts/nestra_ideas.py"
    cp "$SKILL_SRC/scripts/nestra_interventions.py" "$skill_dir/scripts/nestra_interventions.py"
    cp "$SKILL_SRC/scripts/nestra_profiles.py" "$skill_dir/scripts/nestra_profiles.py"
    cp "$SKILL_SRC/scripts/nestra_baseline.py" "$skill_dir/scripts/nestra_baseline.py"
    cp "$SKILL_SRC/scripts/nestra_roadmap.py" "$skill_dir/scripts/nestra_roadmap.py"
    cp "$SKILL_SRC/scripts/run_neon.py" "$skill_dir/scripts/run_neon.py"
    cp "$SKILL_SRC/scripts/run_astra.py" "$skill_dir/scripts/run_astra.py"
    cp "$SKILL_SRC/scripts/calibrate.py" "$skill_dir/scripts/calibrate.py"
    cp "$SKILL_SRC/scripts/intent_fidelity.py" "$skill_dir/scripts/intent_fidelity.py"
    cp "$SKILL_SRC/scripts/verify_delivery.py" "$skill_dir/scripts/verify_delivery.py"
    cp "$SKILL_SRC/scripts/nestra_climb.py" "$skill_dir/scripts/nestra_climb.py"
    cp "$SKILL_SRC/scripts/nestra_review.py" "$skill_dir/scripts/nestra_review.py"
    cp "$SKILL_SRC/scripts/nestra_search.py" "$skill_dir/scripts/nestra_search.py"
    cp "$SKILL_SRC/scripts/nestra_workspace.py" "$skill_dir/scripts/nestra_workspace.py"
    cp "$SKILL_SRC/scripts/nestra_improvements.py" "$skill_dir/scripts/nestra_improvements.py"
    cp "$SKILL_SRC/scripts/nestra_library.py" "$skill_dir/scripts/nestra_library.py"
    cp "$SKILL_SRC/scripts/nestra_readiness.py" "$skill_dir/scripts/nestra_readiness.py"
    cp "$SKILL_SRC/scripts/nestra_architect.py" "$skill_dir/scripts/nestra_architect.py"
    cp "$SKILL_SRC/scripts/nestra_strategy.py" "$skill_dir/scripts/nestra_strategy.py"
    cp "$SKILL_SRC/scripts/nestra_climb_chat.py" "$skill_dir/scripts/nestra_climb_chat.py"
    mkdir -p "$skill_dir/benchmarks"
    cp "$SKILL_SRC/scripts/nestra_app_perf.py" "$skill_dir/scripts/nestra_app_perf.py"
    cp "$SKILL_SRC/scripts/nestra_queue.py" "$skill_dir/scripts/nestra_queue.py"
    cp "$SKILL_SRC/scripts/nestra_learning.py" "$skill_dir/scripts/nestra_learning.py"
    cp "$SKILL_SRC/scripts/nestra_delivery.py" "$skill_dir/scripts/nestra_delivery.py"
    cp "$SKILL_SRC/scripts/nestra_ship.py" "$skill_dir/scripts/nestra_ship.py"
    cp "$SKILL_SRC/scripts/nestra_ship_adapters.py" "$skill_dir/scripts/nestra_ship_adapters.py"
    cp "$SKILL_SRC/scripts/nestra_pipeline.py" "$skill_dir/scripts/nestra_pipeline.py"
    cp "$SKILL_SRC/scripts/nestra_efficiency.py" "$skill_dir/scripts/nestra_efficiency.py"
    cp "$SCRIPT_DIR"/benchmarks/app_perf_chat_*.json "$skill_dir/benchmarks/"
    cp "$SCRIPT_DIR"/benchmarks/climb_routing_*.json "$skill_dir/benchmarks/"
    cp "$SKILL_SRC/scripts/nestra_climb_eval.py" "$skill_dir/scripts/nestra_climb_eval.py"
    cp "$SKILL_SRC/scripts/nestra_run.py" "$skill_dir/scripts/nestra_run.py"
    cp "$SKILL_SRC/scripts/nestra_update.py" "$skill_dir/scripts/nestra_update.py"
    cp "$SKILL_SRC/scripts/nestra_live.py" "$skill_dir/scripts/nestra_live.py"
    cp "$SKILL_SRC/scripts/nestra_worker.py" "$skill_dir/scripts/nestra_worker.py"
    cp "$SKILL_SRC/scripts/nestra_ui.py" "$skill_dir/scripts/nestra_ui.py"
    chmod +x \
      "$skill_dir/scripts/run_neon.py" \
      "$skill_dir/scripts/run_astra.py" \
      "$skill_dir/scripts/calibrate.py" \
      "$skill_dir/scripts/intent_fidelity.py" \
      "$skill_dir/scripts/verify_delivery.py" \
      "$skill_dir/scripts/nestra_baseline.py" \
      "$skill_dir/scripts/nestra_roadmap.py" \
      "$skill_dir/scripts/nestra_app_perf.py" \
      "$skill_dir/scripts/nestra_efficiency.py" \
      "$skill_dir/scripts/nestra_climb_eval.py" \
      "$skill_dir/scripts/nestra_run.py" \
      "$skill_dir/scripts/nestra_ui.py"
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

WRAPPER_MARKER="# nestra-managed-cli-wrapper"

is_managed_wrapper() {
  local f="$1"
  [[ ! -L "$f" && -f "$f" ]] || return 1
  local l1 l2
  l1="$(sed -n '1p' "$f" 2>/dev/null || true)"
  l2="$(sed -n '2p' "$f" 2>/dev/null || true)"
  [[ "$l1" == "#!/usr/bin/env bash" && "$l2" == "$WRAPPER_MARKER" ]]
}

if [[ "$UNINSTALL" -eq 0 ]]; then
  CLI_WRAPPER="$HOME/.local/bin/nestra"
  CLI_TARGET="$HOME/.codex/skills/nestra/scripts/nestra_ui.py"
  if [[ "$TARGET" == "antigravity" ]]; then
    CLI_TARGET="$HOME/.gemini/config/skills/nestra/scripts/nestra_ui.py"
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log ""
    log "  [dry-run] would ensure calibration directory $HOME/.nestra exists"
    log "  [dry-run] would install CLI wrapper $CLI_WRAPPER -> $CLI_TARGET"
  else
    mkdir -p "$HOME/.nestra" "$HOME/.local/bin"
    if [[ -L "$CLI_WRAPPER" ]]; then
      log "  [skip] $CLI_WRAPPER is a symlink; refusing to overwrite symlink target"
    elif [[ -e "$CLI_WRAPPER" ]] && ! is_managed_wrapper "$CLI_WRAPPER"; then
      log "  [skip] $CLI_WRAPPER exists and is not Nestra-managed; leaving untouched"
    else
      cat >"$CLI_WRAPPER" <<EOF
#!/usr/bin/env bash
$WRAPPER_MARKER
if [[ -f "${CLI_TARGET%/*}/nestra_update.py" ]]; then
  exec python3 -I -B "${CLI_TARGET%/*}/nestra_update.py" "\$@"
fi
exec python3 "$CLI_TARGET" "\$@"
EOF
      chmod +x "$CLI_WRAPPER"
      log ""
      log "  [ok] installed CLI wrapper $CLI_WRAPPER"
    fi
  fi

  log ""
  log "==> Environment check"
  for bin in python3 codex agy openssl curl; do
    if command -v "$bin" >/dev/null 2>&1; then
      log "  [ready] $bin -> $(command -v "$bin")"
    elif [[ -x "$HOME/.local/bin/$bin" ]]; then
      log "  [ready] $bin -> $HOME/.local/bin/$bin"
    else
      log "  [missing] $bin (not in PATH; optional unless using the associated feature)"
    fi
  done
  if ! curl --disable --version 2>/dev/null | grep -qw HTTP2; then
    log "  [optional] Native APNs delivery requires curl with HTTP/2 support."
  fi

  log ""
  log "Done! Start a new T3 Code, Codex, or Antigravity session to use Nestra."
  log "Tip: run 'nestra ui' or 'nestra watch' for Mission Control, or steer any prompt with: auto | solo | challenge | negotiate | blind | split | astra | neon"
else
  CLI_WRAPPER="$HOME/.local/bin/nestra"
  if is_managed_wrapper "$CLI_WRAPPER"; then
    REMAINING_TARGET=""
    if [[ -f "$HOME/.codex/skills/nestra/scripts/nestra_ui.py" ]]; then
      REMAINING_TARGET="$HOME/.codex/skills/nestra/scripts/nestra_ui.py"
    elif [[ -f "$HOME/.gemini/config/skills/nestra/scripts/nestra_ui.py" ]]; then
      REMAINING_TARGET="$HOME/.gemini/config/skills/nestra/scripts/nestra_ui.py"
    fi
    if [[ -n "$REMAINING_TARGET" ]]; then
      if [[ "$DRY_RUN" -eq 1 ]]; then
        log "  [dry-run] would repoint CLI wrapper $CLI_WRAPPER -> $REMAINING_TARGET"
      else
        cat >"$CLI_WRAPPER" <<EOF
#!/usr/bin/env bash
$WRAPPER_MARKER
if [[ -f "${REMAINING_TARGET%/*}/nestra_update.py" ]]; then
  exec python3 -I -B "${REMAINING_TARGET%/*}/nestra_update.py" "\$@"
fi
exec python3 "$REMAINING_TARGET" "\$@"
EOF
        chmod +x "$CLI_WRAPPER"
        log "  [ok] repointed CLI wrapper $CLI_WRAPPER -> $REMAINING_TARGET"
      fi
    else
      if [[ "$DRY_RUN" -eq 1 ]]; then
        log "  [dry-run] would remove CLI wrapper $CLI_WRAPPER"
      else
        rm -f "$CLI_WRAPPER"
        log "  [ok] removed CLI wrapper $CLI_WRAPPER"
      fi
    fi
  fi
  log ""
  log "Uninstall complete. (Optional calibration log at ~/.nestra/log.jsonl was left untouched.)"
fi
