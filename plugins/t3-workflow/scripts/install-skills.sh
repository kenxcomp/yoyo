#!/usr/bin/env bash
# install-skills.sh — install or uninstall t3-workflow's skills for T3 Code / Claude.
#
# Usage:
#   bash plugins/t3-workflow/scripts/install-skills.sh                  # symlink into ~/.agents/skills/
#   bash plugins/t3-workflow/scripts/install-skills.sh --claude         # symlink into ~/.claude/skills/
#   bash plugins/t3-workflow/scripts/install-skills.sh --project <repo> # symlink into <repo>/.agents/skills/
#   bash plugins/t3-workflow/scripts/install-skills.sh --target <dir>   # symlink into custom skills dir
#   bash plugins/t3-workflow/scripts/install-skills.sh --with-hooks     # also install PreToolUse test-gate hooks (Claude/Antigravity/Codex)
#   bash plugins/t3-workflow/scripts/install-skills.sh --check          # verify installation (add --with-hooks to check hooks too)
#   bash plugins/t3-workflow/scripts/install-skills.sh --uninstall      # remove symlinks (add --with-hooks to uninstall hooks too)
#
# Compatible with macOS bash 3.2.

set -u

HERE=$(cd "$(dirname "$0")" && pwd -P)
PLUGIN_ROOT=$(cd "$HERE/.." && pwd -P)
SKILLS_SRC="$PLUGIN_ROOT/skills"
SKILLS="t3-branch-coordinator t3-branch-dispatcher t3-tdd-adversarial t3-task-cleanup t3-autonomous-mode t3-handoff t3-model-settings t3-retry t3-insights"

die() { printf 'install-skills: %s\n' "$*" >&2; exit 2; }

resolve_link_target() {
  perl -MCwd=abs_path -e '
    my ($p) = @ARGV;
    my $raw = readlink($p);
    exit 1 unless defined $raw;
    if ($raw !~ m{^/}) {
      require File::Basename;
      $raw = File::Basename::dirname($p) . "/" . $raw;
    }
    my $r = abs_path($raw);
    print defined($r) ? $r : $raw;
  ' -- "$1" 2>/dev/null
}

is_owned_symlink() {
  dst="$1"
  expected_src="$2"
  [ -L "$dst" ] || return 1
  resolved=$(resolve_link_target "$dst") || return 1
  [ "$resolved" = "$expected_src" ]
}

TARGET_DIR="$HOME/.agents/skills"
MODE="install"
WITH_HOOKS=0
HOOK_PROJECT=""

while [ $# -gt 0 ]; do
  case "$1" in
    --project)
      [ $# -ge 2 ] && [ -n "${2:-}" ] || die "--project requires a repo path"
      case "$2" in /*) _proj_p="$2" ;; *) _proj_p="./$2" ;; esac
      HOOK_PROJECT="$(cd -- "$_proj_p" && pwd -P)" || die "invalid --project path: $2"
      TARGET_DIR="$HOOK_PROJECT/.agents/skills"
      shift 2
      ;;
    --claude)
      TARGET_DIR="$HOME/.claude/skills"
      shift
      ;;
    --target)
      [ $# -ge 2 ] && [ -n "${2:-}" ] || die "--target requires a directory path"
      TARGET_DIR="$2"
      shift 2
      ;;
    --with-hooks) WITH_HOOKS=1; shift ;;
    --check)     MODE="check"; shift ;;
    --uninstall) MODE="uninstall"; shift ;;
    -h|--help)   sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)           die "unknown arg: $1" ;;
  esac
done

if [ "$MODE" != uninstall ]; then
  for f in scripts/{t3-flow.py,t3-contribution.py,t3-insights.py,t3-policy.py,t3-quality.py,t3-recommend.py,t3-retry.py,t3-test-gate.py,t3-test-scope.py,t3-workflow-state.sh} scripts/{t3-autonomous-state,t3-handoff,t3-handoff-thread,t3-delegate-dispatch}.sh \
           model-settings/{panel,settings,batches,bridge,profiles,downgrade}.py \
           model-settings/web/{index.html,app.js,elements.js,i18n.js,style.css,profile-copy.js,profiles.js,profiles.css} \
           retry/{__init__,snapshots,store,panel}.py \
           retry/web/{index.html,style.css,app.js} \
           recommendations/{__init__,cache,evidence,panel}.py \
           policy/{__init__,preferences,routing,dispatch,standard,test_gate,test_scope,tdd}.py \
           communication/{__init__,contracts,delivery,state,cards,store,evidence,group_outbox,group_store,groups,group_receipts,group_commands,group_cli}.py \
           observability/{__init__,__main__,report,store,insights,quality,quality_report,comparisons,retention,contribution,contribution_report,review_evidence,review_stats}.py \
           references/{communication,legacy-coordinator,test-scope,stage2,stage3,delivery,incident,insights,contributions,observability,model-calibration,policy,standard}.md \
           references/recommend-example.json references/{command,event,risk,strategy,quality-event,disposition,test-policy,group-command,group-notification,group-cleanup-receipt}.schema.json; do
    [ -r "$PLUGIN_ROOT/$f" ] || die "missing workflow resource: $f"
  done
fi

case "$MODE" in
  install)
    # Keep plugins independently installable. Preflight the entire set before
    # writing any link so a later conflict cannot leave a mixed installation.
    for s in $SKILLS; do
      src="$SKILLS_SRC/$s"
      dst="$TARGET_DIR/$s"
      [ -f "$src/SKILL.md" ] || die "missing source skill: $src"
      if [ -L "$dst" ]; then
        is_owned_symlink "$dst" "$src" || die "refusing to overwrite foreign symlink at $dst (expected $src)"
      elif [ -e "$dst" ]; then
        die "refusing to overwrite non-symlink at $dst — move or remove it first"
      fi
    done
    mkdir -p -- "$TARGET_DIR" || die "cannot create $TARGET_DIR"
    for s in $SKILLS; do
      src="$SKILLS_SRC/$s"
      dst="$TARGET_DIR/$s"
      if is_owned_symlink "$dst" "$src"; then
        printf 'UNCHANGED %s\n' "$dst"
        continue
      fi
      [ ! -e "$dst" ] && [ ! -L "$dst" ] || die "destination changed: $dst"
      ln -s -- "$src" "$dst" || die "failed to symlink $dst -> $src"
      printf 'INSTALLED %s -> %s\n' "$dst" "$src"
    done
    printf 'PLUGIN_ROOT=%s\n' "$PLUGIN_ROOT"
    if [ "$WITH_HOOKS" -eq 1 ]; then
      if [ -n "$HOOK_PROJECT" ]; then
        python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" install-hooks --all --project "$HOOK_PROJECT" || die "failed to install project test-gate hooks"
      else
        python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" install-hooks --all || die "failed to install user test-gate hooks"
      fi
    fi
    printf 'Note: restart your T3 Code agent session ("Restart agent session") so the new skills appear.\n'
    ;;
  uninstall)
    for s in $SKILLS; do
      src="$SKILLS_SRC/$s"
      dst="$TARGET_DIR/$s"
      if [ -L "$dst" ]; then
        if is_owned_symlink "$dst" "$src"; then
          rm -f -- "$dst" || die "cannot remove $dst"
          printf 'REMOVED %s\n' "$dst"
        else
          existing=$(resolve_link_target "$dst" || printf '<unresolvable>')
          printf 'SKIPPED %s (foreign symlink -> %s; preserved)\n' "$dst" "$existing"
        fi
      else
        printf 'SKIPPED %s (not a symlink; preserved)\n' "$dst"
      fi
    done
    if [ "$WITH_HOOKS" -eq 1 ]; then
      if [ -n "$HOOK_PROJECT" ]; then
        python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" install-hooks --all --project "$HOOK_PROJECT" --uninstall || die "failed to uninstall project test-gate hooks"
      else
        python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" install-hooks --all --uninstall || die "failed to uninstall user test-gate hooks"
      fi
    fi
    ;;
  check)
    ok=1
    for s in $SKILLS; do
      dst="$TARGET_DIR/$s"
      if [ ! -f "$dst/SKILL.md" ]; then
        printf 'MISSING %s/SKILL.md\n' "$dst"
        ok=0
        continue
      fi
      if ! is_owned_symlink "$dst" "$SKILLS_SRC/$s"; then
        printf 'WRONG SOURCE %s (expected %s)\n' "$dst" "$SKILLS_SRC/$s"
        ok=0
        continue
      fi
      case "$dst" in /*) _dst_p="$dst" ;; *) _dst_p="./$dst" ;; esac
      real_skill=$(cd -- "$_dst_p" && pwd -P)
      real_root=$(cd "$real_skill/../.." && pwd -P)
      if [ -f "$real_root/.codex-plugin/plugin.json" ]; then
        printf 'OK %s (plugin_root=%s)\n' "$s" "$real_root"
      else
        printf 'BROKEN %s (cannot resolve plugin root from %s)\n' "$s" "$real_root"
        ok=0
      fi
    done
    if [ "$WITH_HOOKS" -eq 1 ]; then
      if [ -n "$HOOK_PROJECT" ]; then
        python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" install-hooks --all --project "$HOOK_PROJECT" --check || ok=0
      else
        python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" install-hooks --all --check || ok=0
      fi
    fi
    [ "$ok" -eq 1 ] || exit 1
    ;;
esac
