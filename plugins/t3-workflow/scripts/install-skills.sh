#!/usr/bin/env bash
# install-skills.sh — install or uninstall t3-workflow's skills for T3 Code / Claude.
#
# Usage:
#   bash plugins/t3-workflow/scripts/install-skills.sh                  # symlink into ~/.agents/skills/
#   bash plugins/t3-workflow/scripts/install-skills.sh --claude         # symlink into ~/.claude/skills/
#   bash plugins/t3-workflow/scripts/install-skills.sh --project <repo> # symlink into <repo>/.agents/skills/
#   bash plugins/t3-workflow/scripts/install-skills.sh --target <dir>   # symlink into custom skills dir
#   bash plugins/t3-workflow/scripts/install-skills.sh --with-hooks     # also install PreToolUse test-gate + reporting Stop hooks
#   bash plugins/t3-workflow/scripts/install-skills.sh --hooks-only --reporting-hooks [--check|--uninstall]
#   bash plugins/t3-workflow/scripts/install-skills.sh --hooks-only --test-gate-hooks [--check|--uninstall]
#   bash plugins/t3-workflow/scripts/install-skills.sh --check          # verify installation (add --with-hooks to check hooks too)
#   bash plugins/t3-workflow/scripts/install-skills.sh --uninstall      # remove symlinks (add --with-hooks to uninstall hooks too)
#
# Compatible with macOS bash 3.2.

set -u

HERE=$(cd "$(dirname "$0")" && pwd -P)
PLUGIN_ROOT=$(cd "$HERE/.." && pwd -P)
SKILLS_SRC="$PLUGIN_ROOT/skills"
SKILLS="t3-branch-coordinator t3-branch-dispatcher t3-tdd-adversarial t3-task-cleanup t3-autonomous-mode t3-handoff t3-model-settings t3-retry t3-coordinator-cleanup t3-kerrigan t3-insights"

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
HOOKS_ONLY=0
DO_TEST_GATE_HOOKS=0
DO_REPORTING_HOOKS=0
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
    --with-hooks)       WITH_HOOKS=1; DO_TEST_GATE_HOOKS=1; DO_REPORTING_HOOKS=1; shift ;;
    --hooks-only)       HOOKS_ONLY=1; shift ;;
    --test-gate-hooks)  DO_TEST_GATE_HOOKS=1; shift ;;
    --reporting-hooks)  DO_REPORTING_HOOKS=1; shift ;;
    --check)            MODE="check"; shift ;;
    --uninstall)        MODE="uninstall"; shift ;;
    -h|--help)          sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)                  die "unknown arg: $1" ;;
  esac
done

if [ "$HOOKS_ONLY" -eq 1 ] && [ "$DO_TEST_GATE_HOOKS" -eq 0 ] && [ "$DO_REPORTING_HOOKS" -eq 0 ]; then
  DO_TEST_GATE_HOOKS=1
  DO_REPORTING_HOOKS=1
fi

if [ "$MODE" != uninstall ]; then
  for f in scripts/{t3-autonomous-panel.py,t3-autonomous-patrol.py,t3-cleanup-targets.py,t3-flow.py,t3-contribution.py,t3-coordinator-cleanup.py,t3-cross-repo.py,t3-insights.py,t3-kerrigan.py,t3-native-bridge.py,t3-peer-inquiry.py,t3-policy.py,t3-quality.py,t3-recommend.py,t3-reporting-guard.py,t3-retry.py,t3-sidebar.py,t3-standing.py,t3-test-gate.py,t3-test-scope.py,t3-visual-gate.py,t3-workflow-state.sh} scripts/{t3-autonomous-state,t3-standing-lib,t3-handoff,t3-handoff-thread,t3-delegate-dispatch}.sh \
           model-settings/{panel,settings,batches,bridge,profiles,downgrade}.py \
           model-settings/web/{index.html,app.js,elements.js,i18n.js,style.css,profile-copy.js,profiles.js,profiles.css,ui-mode.js,cleanup.js} \
           retry/{__init__,snapshots,store,panel}.py \
           retry/web/{index.html,style.css,app.js} \
           standing/{__init__,audit,authority,context,dossier,group_engine,location,registry,schema,store,worker_facts,workflow_subject}.py \
           autonomous/{__init__,hints,idle,patrol,pr_evidence,session}.py \
           autonomous_audit/{__init__,archive,confirmations,panel,sessions,view}.py \
           autonomous_audit/web/{app.js,audit.css,index.html} \
           webpanel/{__init__,loopback}.py \
           crossrepo/{__init__,discovery,guard,host,payload,routes}.py \
           inquiry/{__init__,answering,asking,commands,gates,journal,peers,probe,release,resuming,sessions,wire}.py \
           kerrigan/{__init__,inbox,registry,replies,requests,store,wire}.py \
           nativebridge/{__init__,audit,candidate_files,capability,contexts,control,hub,lifecycle,model_settings,operations,paths,project_groups,retry_adapter,router,server}.py \
           sidebar/{__init__,archive,layout,observations,placement,records,tidy}.py \
           cleanup_targets/{__init__,choice,claims,commands,eligibility,entries,execute,facts,journal,mutations,observe,planning,prompts,reasons,remote,store,usage}.py \
           retirement/{__init__,admission,direct,evidence,execute,facts,gitfacts,ledger,listings,messages,phases,plan,preflight,scope,settled,targets}.py \
           recommendations/{__init__,cache,evidence,panel}.py \
           platform_compat/{__init__,platform_info,security,_win32_security,locks,_win32_locks,process,_win32_process,_win32_launch}.py \
           policy/{__init__,preferences,cleanup_preferences,routing,dispatch,shadow,standard,push_guard,test_gate,test_scope,tdd,invocation_error,heavy_build,build_evidence,process_identity,stale_run,run_watch,pause_fence,stop_debt,stop_guard,hook_installer}.py \
           communication/{__init__,contracts,delivery,state,cards,store,evidence,group_outbox,group_store,groups,group_receipts,group_commands,group_cli,cleanup_admission,cleanup_correction,human_evidence,continuation,reconcile,settlement,transport,drift,kenotex_signal,watchdog,host_response,lead_evidence,lead_followup,lead_rotate,lead_turns,worker_observations,run_diagnostics}.py \
           buildoutputs/{__init__,audit,audit_text,cli,detect,discovery,observe,paths,reconcile,register,scan,shell}.py \
           wip/{__init__,allocator,cli,delivery,evidence,flow,marked,origins,projection,recovery,repair,storage}.py \
           visualgate/{__init__,captures,contract,fingerprint,gate,judge,waiver}.py \
           observability/{__init__,__main__,report,store,scope,cleanup,insights,quality,quality_report,comparisons,retention,contribution,contribution_report,review_evidence,review_stats}.py \
           references/{autonomous-mode-protocol,build-outputs,cleanup-targets,coordinator-cleanup,cross-repo,sidebar,standing-rules,communication,legacy-coordinator,requirement-interview,kerrigan,test-scope,stage2,stage3,delivery,incident,insights,lead-rotation,contributions,observability,model-calibration,native-ui-bridge,peer-inquiry,policy,standard,visual-gate,watchdog-template,wip-cap}.md \
           references/recommend-example.json references/{command,event,risk,strategy,quality-event,disposition,test-policy,group-command,group-notification,group-cleanup-receipt,autonomous-state,standing-dossier,standing-rules,standing-audit,autonomous-confirmation,visual-judge}.schema.json; do
    [ -r "$PLUGIN_ROOT/$f" ] || die "missing workflow resource: $f"
  done
fi

run_hook_script() {
  script="$1"
  hmode="$2"
  extra=""
  if [ "$hmode" = "check" ]; then extra="--check"; elif [ "$hmode" = "uninstall" ]; then extra="--uninstall"; fi
  if [ -n "$HOOK_PROJECT" ]; then
    if [ -n "$extra" ]; then
      python3 -B "$PLUGIN_ROOT/scripts/$script" install-hooks --all --project "$HOOK_PROJECT" "$extra"
    else
      python3 -B "$PLUGIN_ROOT/scripts/$script" install-hooks --all --project "$HOOK_PROJECT"
    fi
  else
    if [ -n "$extra" ]; then
      python3 -B "$PLUGIN_ROOT/scripts/$script" install-hooks --all "$extra"
    else
      python3 -B "$PLUGIN_ROOT/scripts/$script" install-hooks --all
    fi
  fi
}

case "$MODE" in
  install)
    if [ "$HOOKS_ONLY" -eq 0 ]; then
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
    fi
    if [ "$DO_TEST_GATE_HOOKS" -eq 1 ]; then
      run_hook_script "t3-test-gate.py" "install" || die "failed to install test-gate hooks"
    fi
    if [ "$DO_REPORTING_HOOKS" -eq 1 ]; then
      run_hook_script "t3-reporting-guard.py" "install" || die "failed to install reporting hooks"
    fi
    if [ "$HOOKS_ONLY" -eq 0 ]; then
      printf 'Note: restart your T3 Code agent session ("Restart agent session") so the new skills appear.\n'
    fi
    ;;
  uninstall)
    if [ "$HOOKS_ONLY" -eq 0 ]; then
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
    fi
    if [ "$DO_TEST_GATE_HOOKS" -eq 1 ]; then
      run_hook_script "t3-test-gate.py" "uninstall" || die "failed to uninstall test-gate hooks"
    fi
    if [ "$DO_REPORTING_HOOKS" -eq 1 ]; then
      run_hook_script "t3-reporting-guard.py" "uninstall" || die "failed to uninstall reporting hooks"
    fi
    ;;
  check)
    ok=1
    if [ "$HOOKS_ONLY" -eq 0 ]; then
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
    fi
    if [ "$DO_TEST_GATE_HOOKS" -eq 1 ]; then
      run_hook_script "t3-test-gate.py" "check" || ok=0
    fi
    if [ "$DO_REPORTING_HOOKS" -eq 1 ]; then
      run_hook_script "t3-reporting-guard.py" "check" || ok=0
    fi
    [ "$ok" -eq 1 ] || exit 1
    ;;
esac
