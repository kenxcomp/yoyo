#!/usr/bin/env bash
# t3-cr-state.sh — configuration, branch state machine, active-round CAS coordinator,
# and findings ledger for the t3-cr-loop T3 Code plugin (v1.4.4).
#
# Subcommands:
#   config-path
#   config-show [--capabilities FILE] [--override-model PROV/MODEL] [--override-effort VAL]
#               [--override-council SPEC] [--single PROV/MODEL[:EFFORT]] [--ignore-project-config]
#   config-set [--file FILE]                       (reads JSON from FILE or stdin)
#   config-authorize-provider PROVIDER_INSTANCE_ID
#   init [--tier high-risk|standard|ui-light] [--routine] [--scope-brief TEXT | --scope-brief-file FILE] [--ignore-project-config|--use-project-config]
#   set-scope-brief (--text TEXT | --file FILE | --clear)
#   next [--base REF] [--purpose P] [--clean-streak N] [--ignore-project-config]
#   prepare --purpose P --mode M --base REF [--since SHA] --slots S1,S2 --owner THREAD_ID [--scope-brief TEXT | --scope-brief-file FILE] [--ignore-project-config]
#   claim-slot ROUND_DIR --slot S --attempt K --owner T --provider P --model M --options-json J
#   record-dispatch ROUND_DIR --slot S --attempt K --owner T --task-id TID --child-thread-id CTID [--child-run-id CRID]
#   update-slot ROUND_DIR --slot S --attempt K --owner T --state ST [--reason R]
#   record-result ROUND_DIR --slot S --attempt K --owner T [--task-id TID] --input RAW_FILE
#   round-summary [ROUND_DIR]
#   cancel-round ROUND_DIR --owner T [--reason R]
#   finish ROUND_DIR [--local-impact EVIDENCE] [--merged MERGED_JSON] [--dismissed-findings FILE] [--partial-approved REASON] [--ignore-project-config]
#   contribution-id ROUND_DIR
#   ack-rules FP [--base REF] [--autonomous-session SESSION_ID] [--ignore-project-config] [NOTE...]
#   downgrade-p1 P1_APPEAL_FP (--all | --classes C1,C2) [--base REF] [--autonomous-session SESSION_ID] [--ignore-project-config] --reason TEXT
#   accept-risk RISK_FP (--all | --classes C1,C2) [--base REF] [--ignore-project-config] [--scope-boundary TEXT] [--autonomous-session SESSION_ID] --reason TEXT
#   adjudicate-scope DISPUTE_FP --classes C1[,C2] --decision out-of-scope|downgrade-to-risk|must-fix (--user-confirmed | --autonomous-session SESSION_ID) --reason TEXT --evidence TEXT [--scope-boundary TEXT] [--base REF] [--ignore-project-config]
#   (ack-rules | downgrade-p1 | accept-risk | adjudicate-scope) --standing-decision FILE FP [--base REF] [--ignore-project-config|--use-project-config]
#   post-rebase-check --old-base REF --new-base REF --pre-head REF [--head REF] [--ignore-project-config]
#   mark-converged [--post-rebase | --post-rebase-fast-pass] [--base REF] [--round ROUND_DIR] [--ignore-project-config]
#   verify-final-gate --base REF [--head SHA] [--require-verified | --allow-superseded-run] [--ignore-project-config]
#   release-state get | set KEY=VAL... | clear
#   diagnose [--base REF] [--ignore-project-config]
#   note TEXT...
#   add SEVERITY TITLE [DETAIL]
#   reset [--ack-split-or-redesign --reason TEXT] | paths | tree-clean
#
# State lives outside the working tree under:
#   $(git rev-parse --git-common-dir)/t3-cr-loop/<branch-key>/{state,ledger.md,rounds/}
# User config lives at:
#   ${T3_CR_LOOP_CONFIG:-$HOME/.config/t3-cr-loop/config.json}
# Optional project override:
#   <repo-root>/.t3-cr-loop.json
#
# Compatible with macOS bash 3.2.

set -u

SELF_VERSION="1.4.4"
HERE=$(cd "$(dirname "$0")" && pwd -P)
RULES="$HERE/review-rules.sh"
PARSER="$HERE/parse-review.pl"
# shellcheck source=cr-tx.sh
. "$HERE/cr-tx.sh"
# shellcheck source=cr-standing.sh
. "$HERE/cr-standing.sh"

die() { printf 't3-cr-state: %s\n' "$*" >&2; exit 2; }

# Persist eligibility with replayable transitions. Enabling metrics later
# must never backfill an opted-out result. The collector rechecks live consent.
cr_receipt_scope() {
  case "${T3_WORKFLOW_METRICS-}" in
    1) ;;
    '')
      [ -f "${HOME:-}/.config/t3-workflow/strategy.json" ] || return 0
      [ -f "$HERE/../../t3-workflow/policy/preferences.py" ] || return 0
      python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from policy.preferences import metrics_enabled; sys.exit(not metrics_enabled())' \
        "$HERE/../../t3-workflow" </dev/null 9>&- 2>/dev/null || return 0 ;;
    *) return 0 ;;
  esac
  if [ -n "${T3_MODEL_WORKFLOW:-}" ]; then printf 'bound'; else printf 'standalone'; fi
}

# Timing is optional. A minimal Perl installation must still seal the round.
cr_receipt_time_ms() {
  perl -MTime::HiRes -e 'print int(Time::HiRes::time() * 1000)' 2>/dev/null \
    || printf 't3-cr-state: review timing unavailable (gate unchanged)\n' >&2
}

# The observer sees only committed state. It never determines a gate, and
# a standalone install has no Python or workflow collector requirement.
observe_cr() {
  case "${T3_WORKFLOW_METRICS-}" in
    1) ;;
    '') [ -f "${HOME:-}/.config/t3-workflow/strategy.json" ] || return 0 ;;
    *) return 0 ;;
  esac
  [ -f "$HERE/../../t3-workflow/scripts/t3-contribution.py" ] && [ -f "$HERE/t3-cr-observe.py" ] && command -v python3 >/dev/null || return 0
  python3 -I -B "$HERE/t3-cr-observe.py" "$ROOT" "$STATE_DIR" "$@" </dev/null 9>&- 2>/dev/null \
    || printf 't3-cr-state: review metrics unavailable for %s (gate unchanged)\n' "$1" >&2
  return 0
}

cmd_contribution_id() {
  [ "$#" -eq 1 ] || die "contribution-id: ROUND_DIR required"
  resolve_paths
  d=$(validate_round_dir "$1") || exit 2
  python3 -I -B "$HERE/t3-cr-observe.py" "$ROOT" "$STATE_DIR" id "$d" || die "cannot read review identity"
}

self_path() {
  case "$0" in
    /*) printf '%s\n' "$0" ;;
    *) printf '%s/%s\n' "$(cd "$(dirname "$0")" && pwd -P)" "$(basename "$0")" ;;
  esac
}

now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

is_uint() { case "${1:-}" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }

user_config_path() {
  printf '%s\n' "${T3_CR_LOOP_CONFIG:-$HOME/.config/t3-cr-loop/config.json}"
}

# ---------------------------------------------------------------- paths ----

branch_state_key() {
  printf '%s' "$1" | sed 's#/#__#g; s#[^A-Za-z0-9._-]#-#g'
}

compute_risk_fp() {
  perl -MDigest::SHA=sha256_hex -e 'print substr(sha256_hex(join("|", @ARGV)), 0, 16)' -- "$1" "$2" "$3" "$4" "$5"
}

save_scope_brief() {
  _ssb_mode="$1"; _ssb_val="${2:-}"
  _ssb_dst="$STATE_DIR/scope-brief.md"
  [ ! -L "$_ssb_dst" ] && [ ! -d "$_ssb_dst" ] || die "scope-brief: refusing symlink or directory at $_ssb_dst"
  if [ "$_ssb_mode" = "clear" ]; then
    rm -f -- "$_ssb_dst" || die "scope-brief: cannot remove $_ssb_dst"
    return 0
  fi
  _ssb_tmp="$_ssb_dst.tmp.$$"
  if [ "$_ssb_mode" = "file" ]; then
    [ -n "$_ssb_val" ] || die "scope-brief: file path is required"
    [ ! -L "$_ssb_val" ] && [ -f "$_ssb_val" ] || die "scope-brief: file not found or not a regular file: $_ssb_val"
    perl -e '
      use strict; use warnings;
      my ($src, $dst) = @ARGV;
      open(my $in, "<:raw", $src) or die "cannot open $src: $!\n";
      local $/; my $raw = <$in>; close $in or die "cannot close $src: $!\n";
      $raw = "" unless defined $raw;
      die "scope-brief file is empty\n" unless $raw =~ /\S/;
      die "scope-brief exceeds 32768 bytes — keep boundary brief concise\n" if length($raw) > 32768;
      open(my $out, ">:raw", $dst) or die "cannot write $dst: $!\n";
      print $out $raw;
      print $out "\n" unless $raw =~ /\n\z/;
      close $out or die "cannot close $dst: $!\n";
    ' -- "$_ssb_val" "$_ssb_tmp" || { rm -f -- "$_ssb_tmp"; die "scope-brief: invalid file '$_ssb_val'"; }
  elif [ "$_ssb_mode" = "text" ]; then
    perl -e '
      use strict; use warnings;
      my ($txt, $dst) = @ARGV;
      die "scope-brief text must be non-empty\n" unless defined $txt && $txt =~ /\S/;
      die "scope-brief exceeds 32768 bytes — keep boundary brief concise\n" if length($txt) > 32768;
      open(my $out, ">:raw", $dst) or die "cannot write $dst: $!\n";
      print $out $txt;
      print $out "\n" unless $txt =~ /\n\z/;
      close $out or die "cannot close $dst: $!\n";
    ' -- "$_ssb_val" "$_ssb_tmp" || { rm -f -- "$_ssb_tmp"; die "scope-brief: invalid text"; }
  else
    die "scope-brief: internal mode error '$_ssb_mode'"
  fi
  chmod 0600 "$_ssb_tmp" || { rm -f -- "$_ssb_tmp"; die "scope-brief: cannot chmod $_ssb_tmp"; }
  mv -f -- "$_ssb_tmp" "$_ssb_dst" || { rm -f -- "$_ssb_tmp"; die "scope-brief: cannot save $_ssb_dst"; }
}

count_diff_lines() {
  _cdl_base="$1"; _cdl_head="$2"
  [ -n "$_cdl_base" ] && [ -n "$_cdl_head" ] || { printf '0\n'; return 0; }
  git -C "$ROOT" diff --numstat "$_cdl_base...$_cdl_head" 2>/dev/null \
    | awk '$1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/ { s += $1 + $2 } END { printf "%d\n", s + 0 }'
}

# Copy a regular non-symlink source file ONCE into an exclusively created (O_EXCL, 0600->0400)
# private snapshot inside $dir, returning SNAP_PATH= and SNAP_SHA= (immune to leading '-',
# PID collisions, and symlink TOCTOU).
snapshot_regular_file() {
  _srf_src="$1"; _srf_dir="$2"; _srf_pfx="$3"
  perl -MFcntl=O_RDONLY,O_WRONLY,O_CREAT,O_EXCL -MDigest::SHA=sha256_hex -e '
    use strict; use warnings;
    my ($src, $dir, $pfx) = @ARGV;
    my $o_nofollow = eval { Fcntl::O_NOFOLLOW() } || 0;
    die "refusing symlink input: $src\n" if -l $src;
    sysopen(my $ifh, $src, O_RDONLY | $o_nofollow) or die "cannot open input $src: $!\n";
    if (!-f $ifh) { close $ifh; die "input is not a regular file: $src\n"; }
    binmode($ifh, ":raw");
    local $/;
    my $bytes = <$ifh>;
    close $ifh or die "cannot close input $src: $!\n";
    $bytes = "" unless defined $bytes;
    my $sha = sha256_hex($bytes);
    my ($dst, $ofh);
    for (1 .. 32) {
      my $rnd = sprintf("%08x%08x", int(rand(0xFFFFFFFF)), int(rand(0xFFFFFFFF)));
      my $cand = "$dir/.$pfx.$$.$rnd.tmp";
      if (sysopen($ofh, $cand, O_WRONLY | O_CREAT | O_EXCL, 0600)) {
        $dst = $cand;
        last;
      }
      $ofh = undef;
    }
    die "cannot create exclusive private snapshot in $dir\n" unless defined $dst && $ofh;
    binmode($ofh, ":raw");
    chmod(0600, $dst);
    print $ofh $bytes or do { close $ofh; unlink $dst; die "cannot write snapshot $dst: $!\n"; };
    close $ofh or do { unlink $dst; die "cannot close snapshot $dst: $!\n"; };
    chmod(0400, $dst);
    print "SNAP_PATH=$dst\nSNAP_SHA=$sha\n";
  ' -- "$_srf_src" "$_srf_dir" "$_srf_pfx"
}

resolve_git_common_dir() {
  _rgc_root="${1:-}"
  if [ -n "$_rgc_root" ]; then
    _rgc_cd=$(git -C "$_rgc_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _rgc_cd=""
    case "$_rgc_cd" in
      /*) ;;
      *) _rgc_cd=$(git -C "$_rgc_root" rev-parse --git-common-dir 2>/dev/null) || _rgc_cd=""
         case "$_rgc_cd" in /*) ;; '') ;; *) _rgc_cd="$_rgc_root/$_rgc_cd" ;; esac ;;
    esac
  else
    _rgc_cd=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _rgc_cd=""
    case "$_rgc_cd" in
      /*) ;;
      *) _rgc_cd=$(git rev-parse --git-common-dir 2>/dev/null) || _rgc_cd=""
         case "$_rgc_cd" in /*) ;; '') ;; *) _rgc_cd="$(pwd -P)/$_rgc_cd" ;; esac ;;
    esac
  fi
  [ -n "$_rgc_cd" ] && [ -d "$_rgc_cd" ] || return 1
  (cd "$_rgc_cd" && pwd -P)
}

resolve_paths() {
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not inside a git work tree"
  BRANCH=$(git branch --show-current 2>/dev/null)
  [ -n "$BRANCH" ] || die "detached HEAD — check out a branch first"
  ROOT=$(git rev-parse --show-toplevel) || die "cannot resolve repository root"
  common=$(resolve_git_common_dir "$ROOT") || die "cannot resolve git common dir"
  KEY=$(branch_state_key "$BRANCH")
  STATE_DIR="$common/t3-cr-loop/$KEY"
  STATE="$STATE_DIR/state"
  LEDGER="$STATE_DIR/ledger.md"
}

sget() { [ -f "$STATE" ] || return 0; sed -n "s/^$1=//p" "$STATE" | tail -n 1; }
snum() { v=$(sget "$1"); is_uint "$v" && printf '%s\n' "$v" || printf '0\n'; }
has_state_key() { [ -f "$STATE" ] && grep -q "^$1=" "$STATE" 2>/dev/null; }

recover_staged_reset() {
  _rs_staged="$STATE_DIR.reset-staged"
  if [ -d "$_rs_staged" ] && [ ! -L "$_rs_staged" ]; then
    if [ ! -e "$STATE_DIR" ]; then
      mv "$_rs_staged" "$STATE_DIR" || die "cannot recover staged reset dir $_rs_staged"
    else
      rm -rf "$_rs_staged" || die "cannot clean stale staged reset dir $_rs_staged"
    fi
  fi
}

BRANCH_SCOPED_KEYS="cycles_started cycles_completed cycle_resets_acked routine_review routine_escalated cr_loop_tier tier_floor ui_light_round reset_pending_init"

write_fresh_state_template() {
  _wfs_dst="$1"; _wfs_ts="$2"; _wfs_cs="${3:-0}"; _wfs_cc="${4:-0}"; _wfs_ack="${5:-0}"
  {
    printf 'branch=%s\n' "$BRANCH"
    printf 'created_at=%s\n' "$_wfs_ts"
    printf 'review_nonce=%s-%s-%s\n' "$$" "$RANDOM" "$RANDOM"
    printf 'rounds_started=0\nrounds_total=0\nlatest_finished_round=0\nrounds_in_cycle=0\ncycle_open=0\n'
    printf 'cycles_started=%s\ncycles_completed=%s\ncycle_resets_acked=%s\n' "$_wfs_cs" "$_wfs_cc" "$_wfs_ack"
    printf 'dirty_since_step_back=0\nstep_backs_done=0\nnext_class_id=1\nclean_streak=0\n'
  } > "$_wfs_dst"
}

parse_legacy_ledger_cycles() {
  _plc_led="$1"; _plc_st="$2"
  perl -e '
    use strict; use warnings;
    my ($led, $st) = @ARGV;
    my %seen_rounds;
    my ($completed, $open_ord, $had_rounds_after_conv, $had_ack_reset) = (0, 0, 0, 0);
    my ($last_routine_head, $only_same_head_confirm, $confirm_dirty_pending_accept) = ("", 0, 0);
    if (length($led) && -f $led && !-l $led && open(my $lf, "<:encoding(UTF-8)", $led)) {
      while (my $l = <$lf>) {
        if ($l =~ /^- note .*?: cycle-budget-reset \(/) {
          $had_ack_reset = 1;
          %seen_rounds = (); $completed = 0; $open_ord = 0; $had_rounds_after_conv = 0;
          $last_routine_head = ""; $only_same_head_confirm = 0; $confirm_dirty_pending_accept = 0;
        } elsif ($l =~ /^## Converged at ([0-9a-f]+)\b/) {
          my $conv_head = $1;
          my $is_routine = ($l =~ /\broutine:/) ? 1 : 0;
          my $rsf = ($l =~ /\(rounds so far:\s*(\d+)\b/) ? "r:$1" : "";
          if (length($rsf) && $seen_rounds{$rsf}) {
            # Duplicate retry of mark-converged on the same cumulative round — already counted or merged.
          } elsif (!$is_routine && length($last_routine_head) && $conv_head eq $last_routine_head
                   && $only_same_head_confirm && !$confirm_dirty_pending_accept) {
            # Same-HEAD routine->strict policy upgrade continues the same cycle (do not double-count).
            $seen_rounds{$rsf} = 1 if length($rsf);
            $last_routine_head = "";
            $only_same_head_confirm = 0;
            $confirm_dirty_pending_accept = 0;
          } else {
            $seen_rounds{$rsf} = 1 if length($rsf);
            $completed++;
            if ($is_routine) {
              $last_routine_head = $conv_head;
              $only_same_head_confirm = 1;
              $confirm_dirty_pending_accept = 0;
            } else {
              $last_routine_head = "";
              $only_same_head_confirm = 0;
              $confirm_dirty_pending_accept = 0;
            }
          }
          $open_ord = 0;
          $had_rounds_after_conv = 0;
        } elsif ($l =~ /^## Round \d+ (?:\x{2014}|--?) [a-z-]+ \(([^)]+)\)(?: (?:\x{2014}|--?) ([0-9a-f]+))?/) {
          my $purp = $1;
          my $rhead = $2 // "";
          $had_rounds_after_conv = 1;
          if ($purp ne "post-rebase-confirmation") {
            if (length($last_routine_head) && $purp eq "confirmation-full" && $rhead eq $last_routine_head
                && $only_same_head_confirm) {
              if ($l =~ / (?:\x{2014}|--?) dirty \(/) {
                $confirm_dirty_pending_accept = 1;
                $open_ord = 1;
              } else {
                $confirm_dirty_pending_accept = 0;
              }
            } else {
              $open_ord = 1;
              $only_same_head_confirm = 0;
              $confirm_dirty_pending_accept = 0;
            }
          }
        } elsif ($confirm_dirty_pending_accept && $l =~ /^- note .*?: (?:accepted-risk|scope-excluded) \(/) {
          $confirm_dirty_pending_accept = 0;
          $open_ord = 0;
        }
      }
      close $lf;
    }
    my %st_kv;
    if (length($st) && -f $st && !-l $st && open(my $sf, "<:raw", $st)) {
      while (my $l = <$sf>) {
        chomp $l;
        if ($l =~ /^([A-Za-z0-9_]+)=(.*)$/) { $st_kv{$1} = $2; }
      }
      close $sf;
    }
    if ($completed == 0 && length($st_kv{base_converged_head} // "")) {
      $completed = 1;
    }
    if (!$had_rounds_after_conv) {
      my $ric = $st_kv{rounds_in_cycle} // "0";
      my $lrp = $st_kv{last_reviewed_purpose} // "";
      if ($ric =~ /^\d+$/ && int($ric) > 0 && $lrp ne "post-rebase-confirmation") {
        $open_ord = 1;
      }
    }
    print "COMPLETED=$completed\nOPEN=$open_ord\nHAD_ACK_RESET=$had_ack_reset\n";
  ' -- "$_plc_led" "$_plc_st" 2>/dev/null
}

infer_legacy_cycle_counts() {
  _ilc_arch_cs=0; _ilc_arch_cc=0
  _ilc_parent=$(dirname "$STATE_DIR")
  _ilc_base=$(basename "$STATE_DIR")
  if [ -d "$_ilc_parent" ]; then
    for _ilc_arch in "$_ilc_parent/$_ilc_base".archived-*; do
      [ -d "$_ilc_arch" ] && [ ! -L "$_ilc_arch" ] || continue
      _ilc_ast="$_ilc_arch/state"
      _ilc_aled="$_ilc_arch/ledger.md"
      [ -f "$_ilc_ast" ] && [ ! -L "$_ilc_ast" ] || continue
      _ilc_abr=$(sed -n 's/^branch=//p' "$_ilc_ast" | tail -n 1)
      [ "$_ilc_abr" = "$BRANCH" ] || continue
      _ilc_ahas_cs=0; grep -q '^cycles_started=' "$_ilc_ast" 2>/dev/null && _ilc_ahas_cs=1
      _ilc_ahas_cc=0; grep -q '^cycles_completed=' "$_ilc_ast" 2>/dev/null && _ilc_ahas_cc=1
      if [ "$_ilc_ahas_cs" -eq 1 ] || [ "$_ilc_ahas_cc" -eq 1 ]; then
        _ilc_acs=$(sed -n 's/^cycles_started=//p' "$_ilc_ast" | tail -n 1)
        _ilc_acc=$(sed -n 's/^cycles_completed=//p' "$_ilc_ast" | tail -n 1)
        is_uint "$_ilc_acs" || _ilc_acs=0
        is_uint "$_ilc_acc" || _ilc_acc=0
        _ilc_arch_cs="$_ilc_acs"
        _ilc_arch_cc="$_ilc_acc"
      else
        _ilc_out=$(parse_legacy_ledger_cycles "$_ilc_aled" "$_ilc_ast")
        _ilc_c=$(printf '%s\n' "$_ilc_out" | sed -n 's/^COMPLETED=//p' | head -n 1); is_uint "$_ilc_c" || _ilc_c=0
        _ilc_o=$(printf '%s\n' "$_ilc_out" | sed -n 's/^OPEN=//p' | head -n 1); is_uint "$_ilc_o" || _ilc_o=0
        _ilc_r=$(printf '%s\n' "$_ilc_out" | sed -n 's/^HAD_ACK_RESET=//p' | head -n 1); is_uint "$_ilc_r" || _ilc_r=0
        if [ "$_ilc_r" -eq 1 ]; then
          _ilc_arch_cs=$(( _ilc_c + _ilc_o ))
          _ilc_arch_cc="$_ilc_c"
        else
          _ilc_arch_cs=$(( _ilc_arch_cs + _ilc_c + _ilc_o ))
          _ilc_arch_cc=$(( _ilc_arch_cc + _ilc_c ))
        fi
      fi
    done
  fi
  C_OPEN=0
  if [ -f "$STATE" ] && [ ! -L "$STATE" ]; then
    _ilc_lout=$(parse_legacy_ledger_cycles "$LEDGER" "$STATE")
    _ilc_lc=$(printf '%s\n' "$_ilc_lout" | sed -n 's/^COMPLETED=//p' | head -n 1); is_uint "$_ilc_lc" || _ilc_lc=0
    _ilc_lo=$(printf '%s\n' "$_ilc_lout" | sed -n 's/^OPEN=//p' | head -n 1); is_uint "$_ilc_lo" || _ilc_lo=0
    _ilc_lr=$(printf '%s\n' "$_ilc_lout" | sed -n 's/^HAD_ACK_RESET=//p' | head -n 1); is_uint "$_ilc_lr" || _ilc_lr=0
    if [ "$_ilc_lr" -eq 1 ]; then
      _ilc_arch_cs=0; _ilc_arch_cc=0
    fi
    C_COMPLETED=$(( _ilc_arch_cc + _ilc_lc ))
    C_STARTED=$(( _ilc_arch_cs + _ilc_lc + _ilc_lo ))
    C_OPEN="$_ilc_lo"
  else
    C_COMPLETED="$_ilc_arch_cc"
    C_STARTED="$_ilc_arch_cs"
  fi
  if [ "$C_STARTED" -lt "$C_COMPLETED" ]; then
    C_STARTED="$C_COMPLETED"
  fi
}

ensure_state() {
  recover_staged_reset
  mkdir -p "$STATE_DIR/rounds" || die "cannot create $STATE_DIR"
  validate_branch_ownership
  recover_pending_tx
  inspect_active_round recover
  if [ ! -f "$STATE" ]; then
    infer_legacy_cycle_counts
    tmp="$STATE.tmp.$$"
    write_fresh_state_template "$tmp" "$(now_utc)" "$C_STARTED" "$C_COMPLETED" 0 && mv "$tmp" "$STATE" \
      || { rm -f "$tmp"; die "cannot initialize $STATE"; }
  elif ! has_state_key cycles_started && ! has_state_key cycles_completed; then
    infer_legacy_cycle_counts
    _mig_tmp="$STATE.mig.$$"
    if [ "$C_OPEN" -eq 0 ]; then
      build_state_file "$_mig_tmp" "cycles_started=$C_STARTED" "cycles_completed=$C_COMPLETED" "cycle_open=0" "rounds_in_cycle=0" "dirty_since_step_back=0" "step_backs_done=0" \
        && mv "$_mig_tmp" "$STATE" || { rm -f "$_mig_tmp"; die "cannot migrate legacy cycle counters in $STATE"; }
    else
      build_state_file "$_mig_tmp" "cycles_started=$C_STARTED" "cycles_completed=$C_COMPLETED" "cycle_open=$C_OPEN" \
        && mv "$_mig_tmp" "$STATE" || { rm -f "$_mig_tmp"; die "cannot migrate legacy cycle counters in $STATE"; }
    fi
  fi
  if [ ! -f "$LEDGER" ]; then
    ltmp="$LEDGER.tmp.$$"
    {
      printf '# t3-cr-loop findings ledger — %s\n\n' "$BRANCH"
      printf 'Append-only. Class ids (C1, C2, ...) are stable for this branch. Reviewers must not\n'
      printf 're-report a class listed here; a reopened class cites its id ("[C3] ...").\n'
      printf 'Author notes mark classes fixed / deferred / accepted / wontfix / codified.\n'
    } > "$ltmp" && mv "$ltmp" "$LEDGER" || { rm -f "$ltmp"; die "cannot initialize $LEDGER"; }
  fi
}

is_cycle_open() {
  if has_state_key cycle_open; then
    _ico_v=$(snum cycle_open)
    [ "$_ico_v" -eq 1 ] && printf '1\n' || printf '0\n'
    return 0
  fi
  if ! has_state_key cycles_started && ! has_state_key cycles_completed; then
    infer_legacy_cycle_counts
    printf '%s\n' "$C_OPEN"
    return 0
  fi
  _ico_ric=$(snum rounds_in_cycle)
  if [ "$_ico_ric" -gt 0 ] && [ "$(sget last_reviewed_purpose)" != "post-rebase-confirmation" ]; then
    printf '1\n'
  else
    printf '0\n'
  fi
}

branch_cycle_counts() {
  _bcc_has_cs=0; has_state_key cycles_started && _bcc_has_cs=1
  _bcc_has_cc=0; has_state_key cycles_completed && _bcc_has_cc=1
  if [ "$_bcc_has_cs" -eq 0 ] && [ "$_bcc_has_cc" -eq 0 ]; then
    infer_legacy_cycle_counts
  else
    C_STARTED=$(snum cycles_started)
    C_COMPLETED=$(snum cycles_completed)
    if [ "$C_STARTED" -lt "$C_COMPLETED" ]; then
      C_STARTED="$C_COMPLETED"
    fi
    if [ "$(is_cycle_open)" -eq 1 ] && [ "$C_STARTED" -eq 0 ]; then
      C_STARTED=1
    fi
  fi
  CYCLES_USED="$C_STARTED"
  if [ "$C_COMPLETED" -gt "$CYCLES_USED" ]; then
    CYCLES_USED="$C_COMPLETED"
  fi
}

# The recorded convergence closed its cycle on ui-light evidence, which does not count
# in tier $1. Fresh rounds continue that cycle, on this HEAD or a later one.
continues_ui_light_cycle() {
  [ -n "$1" ] && [ "$1" != ui-light ] && [ "$(is_cycle_open)" -eq 0 ] && [ -n "$(sget base_converged_head)" ] || return 1
  case "$(sget base_converged_skip_p3)" in *ui-light-v1:*) return 0 ;; *) return 1 ;; esac
}

# Single authority for cross-cycle budget, convergence hold, post-rebase resume,
# and same-HEAD routine->strict escalation upgrade across next/prepare/mark-converged/diagnose.
eval_cycle_budget() {
  _ecb_head="$1"; _ecb_base="${2:-}"; _ecb_cs="${3:-0}"; _ecb_purp="${4:-}"
  read_convergence
  branch_cycle_counts
  CB_CONV_RECORDED=0
  if [ -n "$bch" ] && [ "$bch" = "$_ecb_head" ] && { [ -z "$_ecb_base" ] || [ "$bcb" = "$_ecb_base" ]; }; then
    CB_CONV_RECORDED=1
  elif [ -n "$bch" ] && [ -n "$prh" ] && [ "$prh" = "$_ecb_head" ] && { [ -z "$_ecb_base" ] || [ "$prb" = "$_ecb_base" ]; }; then
    CB_CONV_RECORDED=1
  fi
  _ecb_lcp=$(sget last_clean_purpose)
  _ecb_is_pr_clean=0
  if [ "$_ecb_lcp" = "post-rebase-confirmation" ]; then
    _ecb_is_pr_clean=1
  elif [ -z "$_ecb_lcp" ] && [ "$(sget last_reviewed_purpose)" = "post-rebase-confirmation" ] && [ "$(sget last_reviewed_head)" = "$_ecb_head" ]; then
    _ecb_is_pr_clean=1
  fi
  CB_POST_REBASE_READY=0
  if [ "$CB_CONV_RECORDED" -eq 0 ] && [ "$_ecb_cs" -ge 1 ] && [ "$(sget last_clean_mode)" = "full" ] && [ "$_ecb_is_pr_clean" -eq 1 ] && [ -n "$bch" ]; then
    CB_POST_REBASE_READY=1
  fi
  CB_CYCLE_OPEN=$(is_cycle_open)
  # The base proof counts, but the confirmation of this HEAD and base does not, for example
  # because it ran in ui-light. One more confirmation is enough, and it takes no cycle.
  CB_POST_REBASE_RETRY=0; CB_RETRY_REASON=""
  if [ "$CB_CONV_RECORDED" -eq 0 ] && [ "$_ecb_cs" -eq 0 ] && [ "$CB_CYCLE_OPEN" -eq 0 ] && [ -n "$bch" ]; then
    _ecb_stale=""
    if [ "$(sget post_rebase_confirmed_head)" = "$_ecb_head" ] && { [ -z "$_ecb_base" ] || [ "$prb" = "$_ecb_base" ]; }; then
      _ecb_stale="$prp"
    elif [ "$_ecb_is_pr_clean" -eq 1 ] && [ "$(sget last_clean_mode)" = "full" ] && [ "$(sget last_clean_head)" = "$_ecb_head" ] && \
         { [ -z "$_ecb_base" ] || [ "$(sget last_clean_base_sha)" = "$_ecb_base" ]; }; then
      _ecb_stale=$(sget last_clean_skip_p3)
    elif [ "$(sget rules_pending_verdict)" = "needs-human" ] && [ "$(sget rules_pending_purpose)" = "post-rebase-confirmation" ] && \
         [ "$(sget rules_pending_head)" = "$_ecb_head" ] && { [ -z "$_ecb_base" ] || [ "$(sget rules_pending_base_sha)" = "$_ecb_base" ]; }; then
      _ecb_stale=$(sget rules_pending_skip_p3)  # ack-rules refuses it too
    fi
    if [ -n "$_ecb_stale" ] && ! policy_matches "$_ecb_stale"; then
      CB_POST_REBASE_RETRY=1; CB_RETRY_REASON="$POLICY_ERR"
    fi
  fi
  CB_ESC_UPGRADE=0
  if continues_ui_light_cycle "$CR_TIER"; then
    CB_ESC_UPGRADE=1
  elif [ "$CB_CONV_RECORDED" -eq 0 ] && [ "$CB_POST_REBASE_READY" -eq 0 ] && [ "$CB_CYCLE_OPEN" -eq 0 ] && [ "$_ecb_cs" -ge 1 ] && [ "$_ecb_is_pr_clean" -eq 0 ] && ! routine_enabled; then
    _ecb_rbch=$(sget base_converged_head)
    _ecb_rbcb=$(sget base_converged_base_sha)
    _ecb_rbcp=$(sget base_converged_skip_p3)
    if [ -n "$_ecb_rbch" ] && [ "$_ecb_rbch" = "$_ecb_head" ] && [ "$_ecb_rbcp" = "routine-v1:$SKIP_P3" ] && { [ -z "$_ecb_base" ] || [ "$_ecb_rbcb" = "$_ecb_base" ]; }; then
      if [ -z "$_ecb_purp" ] || [ "$_ecb_purp" = "confirmation-full" ]; then
        CB_ESC_UPGRADE=1
      fi
    fi
  fi
  CB_OVER_BUDGET=0
  CB_CAP_NEW_BLOCKED=0
  if [ "$MAX_CYCLES" -gt 0 ]; then
    if [ "$CYCLES_USED" -gt "$MAX_CYCLES" ]; then
      CB_OVER_BUDGET=1
    elif [ "$CYCLES_USED" -ge "$MAX_CYCLES" ] && [ "$CB_CYCLE_OPEN" -eq 0 ] && [ "$CB_ESC_UPGRADE" -eq 0 ]; then
      CB_CAP_NEW_BLOCKED=1
    fi
  fi
  CB_BLOCKS_ORDINARY=0
  if [ "$_ecb_purp" != "post-rebase-confirmation" ] && [ "$CB_CONV_RECORDED" -eq 0 ] && [ "$CB_POST_REBASE_READY" -eq 0 ] && [ "$CB_POST_REBASE_RETRY" -eq 0 ]; then
    if [ "$CB_OVER_BUDGET" -eq 1 ] || [ "$CB_CAP_NEW_BLOCKED" -eq 1 ]; then
      CB_BLOCKS_ORDINARY=1
    fi
  fi
}

emit_pending_mandatory_4r() {
  _epm_head="$1"; _epm_base="${2:-}"
  if [ "$(sget risk_pending_mandatory)" = "1" ] && validate_risk_pending_state "$_epm_head" "$_epm_base"; then
    _epm_rpurp=$(sget risk_pending_purpose)
    if [ "${CB_OVER_BUDGET:-0}" -eq 0 ] || { [ "$_epm_rpurp" = "post-rebase-confirmation" ] && [ -n "$(sget risk_pending_prev_bch)" ]; }; then
      printf 'RISK_ACCEPTABLE=1\nRISK_PROMPT_MANDATORY=1\nRISK_FP=%s\nRISK_CLASSES=%s\n' \
        "$(sget risk_pending_fp)" "$(sget risk_pending_classes)"
      return 0
    fi
  fi
  return 1
}

with_branch_lock() {
  resolve_paths
  lockfile="$STATE_DIR.lock"
  mkdir -p "$(dirname "$lockfile")" || die "cannot create $(dirname "$lockfile")"
  command -v perl >/dev/null 2>&1 || die "perl is required (state lock + JSON handling)"
  exec perl -MFcntl=:flock,F_SETFD -MPOSIX -e '
    my $f = shift @ARGV;
    open(my $l, ">>", $f) or do { print STDERR "t3-cr-state: cannot open lock $f: $!\n"; exit 2 };
    my $deadline = time + 30;
    until (flock($l, LOCK_EX | LOCK_NB)) {
      if (time > $deadline) { print STDERR "t3-cr-state: state lock busy for 30s: $f\n"; exit 2 }
      select(undef, undef, undef, 0.1);
    }
    if (fileno($l) != 9) { defined POSIX::dup2(fileno($l), 9) or do { print STDERR "t3-cr-state: dup2: $!\n"; exit 2 } }
    open(my $nine, "+<&=", 9) or do { print STDERR "t3-cr-state: fd 9: $!\n"; exit 2 };
    defined fcntl($nine, F_SETFD, 0) or do { print STDERR "t3-cr-state: fcntl(F_SETFD): $!\n"; exit 2 };
    $ENV{T3_CR_LOCK_HELD} = 1;
    $ENV{T3_CR_LOCK_PATH} = $f;
    exec @ARGV or do { print STDERR "t3-cr-state: exec: $!\n"; exit 2 };
  ' -- "$lockfile" bash "$(self_path)" "$@"
}

# ---------------------------------------------------------------- knobs ----

resolve_knobs() {
  rk_ign_arg="${1:-}"
  PROJECT_CONFIG_IGNORED_ACTIVE=0
  if [ "$rk_ign_arg" = "1" ]; then
    PROJECT_CONFIG_IGNORED_ACTIVE=1
  elif [ "$rk_ign_arg" = "0" ]; then
    PROJECT_CONFIG_IGNORED_ACTIVE=0
  elif [ "${T3_CR_IGNORE_PROJECT_CONFIG:-0}" = "1" ]; then
    PROJECT_CONFIG_IGNORED_ACTIVE=1
  elif [ -n "${STATE:-}" ] && [ -f "$STATE" ] && [ "$(sget ignore_project_config)" = "1" ]; then
    PROJECT_CONFIG_IGNORED_ACTIVE=1
  fi

  cfg_rc=""; cfg_sb=""; cfg_mr=""; cfg_mcr=""; cfg_mc=""; cfg_p3=""; cfg_rr=""; cfg_prar=""; cfg_tier=""
  ucfg=$(user_config_path)
  pcfg=""
  if [ "$PROJECT_CONFIG_IGNORED_ACTIVE" -eq 0 ]; then
    if [ -n "${ROOT:-}" ] && [ -f "$ROOT/.t3-cr-loop.json" ]; then
      pcfg="$ROOT/.t3-cr-loop.json"
    elif git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      cand="$(git rev-parse --show-toplevel)/.t3-cr-loop.json"
      [ -f "$cand" ] && pcfg="$cand"
    fi
  fi
  if [ -f "$ucfg" ] || [ -n "$pcfg" ]; then
    kv_out=$(perl -MJSON::PP -e '
      use strict; use warnings;
      my ($u_path, $p_path) = @ARGV;
      my $J = JSON::PP->new->utf8;
      my %k;
      for my $pair ([$u_path, 0], [$p_path, 1]) {
        my ($path, $is_proj) = @$pair;
        next unless defined $path && length $path && -f $path && !-l $path;
        open(my $fh, "<:raw", $path) or next;
        local $/; my $raw = <$fh>; close $fh;
        my $j = eval { $J->decode($raw) };
        next unless defined $j && ref $j eq "HASH";
        next if $is_proj && exists $j->{authorizedProviders};
        next unless ref($j->{knobs}) eq "HASH";
        my $kh = $j->{knobs};
        for my $ik (qw(roundCap maxStepBacks maxRounds maxClassReopens maxCycles)) {
          if (defined $kh->{$ik} && !ref $kh->{$ik} && $kh->{$ik} =~ /\A[0-9]+\z/) {
            $k{$ik} = $kh->{$ik};
          }
        }
        for my $bk (qw(skipP3 requireRebased prAutoRebase)) {
          next unless exists $kh->{$bk};
          my $v = $kh->{$bk};
          if (JSON::PP::is_bool($v)) { $k{$bk} = $v ? 1 : 0; }
          elsif (defined $v && !ref $v && ($v eq "0" || $v eq "1")) { $k{$bk} = $v; }
        }
        if (defined $kh->{tier} && !ref $kh->{tier} && ($kh->{tier} eq "high-risk" || $kh->{tier} eq "standard" || $kh->{tier} eq "ui-light")) {
          $k{tier} = $kh->{tier};
        }
      }
      print "RC=$k{roundCap}\n" if defined $k{roundCap};
      print "SB=$k{maxStepBacks}\n" if defined $k{maxStepBacks};
      print "MR=$k{maxRounds}\n" if defined $k{maxRounds};
      print "MCR=$k{maxClassReopens}\n" if defined $k{maxClassReopens};
      print "MC=$k{maxCycles}\n" if defined $k{maxCycles};
      print "P3=$k{skipP3}\n" if defined $k{skipP3};
      print "RR=$k{requireRebased}\n" if defined $k{requireRebased};
      print "PRAR=$k{prAutoRebase}\n" if defined $k{prAutoRebase};
      print "TIER=$k{tier}\n" if defined $k{tier};
    ' -- "$ucfg" "$pcfg" 2>/dev/null || true)
    cfg_rc=$(printf '%s\n' "$kv_out" | sed -n 's/^RC=//p' | tail -n 1)
    cfg_sb=$(printf '%s\n' "$kv_out" | sed -n 's/^SB=//p' | tail -n 1)
    cfg_mr=$(printf '%s\n' "$kv_out" | sed -n 's/^MR=//p' | tail -n 1)
    cfg_mcr=$(printf '%s\n' "$kv_out" | sed -n 's/^MCR=//p' | tail -n 1)
    cfg_mc=$(printf '%s\n' "$kv_out" | sed -n 's/^MC=//p' | tail -n 1)
    cfg_p3=$(printf '%s\n' "$kv_out" | sed -n 's/^P3=//p' | tail -n 1)
    cfg_rr=$(printf '%s\n' "$kv_out" | sed -n 's/^RR=//p' | tail -n 1)
    cfg_prar=$(printf '%s\n' "$kv_out" | sed -n 's/^PRAR=//p' | tail -n 1)
    cfg_tier=$(printf '%s\n' "$kv_out" | sed -n 's/^TIER=//p' | tail -n 1)
  fi

  st_tier=""
  if [ -n "${STATE:-}" ] && [ -f "$STATE" ]; then
    st_tier=$(sget cr_loop_tier)
  fi
  tier_explicit=0
  # A stale Stage 3 environment must not undo a recorded risk escalation.
  if [ "$st_tier" = high-risk ] && [ "$(sget routine_escalated)" = 1 ]; then
    CR_TIER=high-risk; tier_explicit=1
  elif [ -n "${CR_LOOP_TIER:-}" ]; then
    CR_TIER="$CR_LOOP_TIER"; tier_explicit=1
  elif [ -n "$st_tier" ]; then
    CR_TIER="$st_tier"; tier_explicit=1
  elif [ -n "$cfg_tier" ]; then
    CR_TIER="$cfg_tier"
  else
    CR_TIER="high-risk"
  fi
  # Nor may it select a tier below a recorded upgrade from ui-light. See cmd_init.
  if [ -n "${STATE:-}" ] && [ -f "$STATE" ]; then
    case "$(sget tier_floor):$CR_TIER" in
      standard:ui-light) CR_TIER=standard; tier_explicit=1 ;;
      high-risk:standard|high-risk:ui-light) CR_TIER=high-risk; tier_explicit=1 ;;
    esac
  fi
  case "$CR_TIER" in
    high-risk) tier_rc=3; tier_mr=8; RISK_PROMPT_ROUND=2 ;;
    standard)  tier_rc=2; tier_mr=6; RISK_PROMPT_ROUND=2 ;;
    ui-light)  tier_rc=2; tier_mr=4; RISK_PROMPT_ROUND=2 ;;
    *) die "CR_LOOP_TIER must be high-risk, standard, or ui-light (got '$CR_TIER')" ;;
  esac

  if [ "$tier_explicit" -eq 1 ]; then
    ROUND_CAP="${CR_LOOP_ROUND_CAP:-$tier_rc}"
    MAX_ROUNDS="${CR_LOOP_MAX_ROUNDS:-$tier_mr}"
  else
    ROUND_CAP="${CR_LOOP_ROUND_CAP:-${cfg_rc:-$tier_rc}}"
    MAX_ROUNDS="${CR_LOOP_MAX_ROUNDS:-${cfg_mr:-$tier_mr}}"
  fi
  MAX_STEP_BACKS="${CR_LOOP_MAX_STEP_BACKS:-${cfg_sb:-1}}"
  MAX_CLASS_REOPENS="${CR_LOOP_MAX_CLASS_REOPENS:-${cfg_mcr:-2}}"
  MAX_CYCLES="${CR_LOOP_MAX_CYCLES:-${cfg_mc:-2}}"
  SKIP_P3="${CR_LOOP_SKIP_P3:-${cfg_p3:-1}}"
  REQUIRE_REBASED="${CR_LOOP_REQUIRE_REBASED:-${cfg_rr:-1}}"
  PR_AUTO_REBASE="${CR_PR_AUTO_REBASE:-${cfg_prar:-1}}"
  is_uint "$ROUND_CAP" || die "CR_LOOP_ROUND_CAP must be a non-negative integer (got '$ROUND_CAP')"
  is_uint "$MAX_STEP_BACKS" || die "CR_LOOP_MAX_STEP_BACKS must be a non-negative integer (got '$MAX_STEP_BACKS')"
  is_uint "$MAX_ROUNDS" || die "CR_LOOP_MAX_ROUNDS must be a non-negative integer (got '$MAX_ROUNDS')"
  is_uint "$MAX_CLASS_REOPENS" || die "CR_LOOP_MAX_CLASS_REOPENS must be a non-negative integer (got '$MAX_CLASS_REOPENS')"
  is_uint "$MAX_CYCLES" || die "CR_LOOP_MAX_CYCLES must be a non-negative integer (got '$MAX_CYCLES')"
  case "$SKIP_P3" in 0|1) ;; *) die "CR_LOOP_SKIP_P3 must be 0 or 1 (got '$SKIP_P3')" ;; esac
  case "$REQUIRE_REBASED" in 0|1) ;; *) die "CR_LOOP_REQUIRE_REBASED must be 0 or 1 (got '$REQUIRE_REBASED')" ;; esac
  case "$PR_AUTO_REBASE" in 0|1) ;; *) die "CR_PR_AUTO_REBASE must be 0 or 1 (got '$PR_AUTO_REBASE')" ;; esac
}

# Adopt the policy that `prepare` pinned in the round's meta. Classification and
# gates must not follow a later change of environment or config. Rounds of an
# older engine have none of these fields: they keep live policy and an empty
# ROUND_TIER. CR_TIER stays live for routine eligibility and escalation.
load_round_policy() {
  _rp_values=$(perl -e '
    use strict; use warnings;
    my @names = qw(severity_policy cr_tier skip_p3 round_cap max_step_backs max_rounds max_class_reopens max_cycles risk_prompt_round);
    my %got = map { $_ => [] } @names;
    open(my $fh, "<", $ARGV[0]) or die "cannot read round meta\n";
    while (my $line = <$fh>) {
      chomp $line;
      push @{$got{$1}}, $2 if $line =~ /\A([a-z0-9_]+)=(.*)\z/ && $got{$1};
    }
    close $fh or die "cannot read round meta\n";
    exit 0 unless grep { @$_ } values %got;
    for my $name (@names) { die "round policy needs exactly one $name\n" unless @{$got{$name}} == 1; }
    my ($policy, $tier, @numbers) = map { $got{$_}[0] } @names;
    die "unknown round policy\n" unless $policy eq "test-only-v1";
    die "unknown round tier\n" unless $tier =~ /\A(?:high-risk|standard|ui-light)\z/;
    die "invalid round policy value\n" if $numbers[0] !~ /\A[01]\z/ || grep { !/\A[0-9]+\z/ } @numbers;
    print join(" ", $tier, @numbers);
  ' -- "$1/meta") || die "finish: invalid policy snapshot in $1/meta"
  ROUND_TIER=""
  [ -n "$_rp_values" ] || return 0
  read -r ROUND_TIER SKIP_P3 ROUND_CAP MAX_STEP_BACKS MAX_ROUNDS MAX_CLASS_REOPENS MAX_CYCLES RISK_PROMPT_ROUND <<EOP
$_rp_values
EOP
}

# --------------------------------------------------------------- config ----

cmd_config_path() {
  u=$(user_config_path)
  p=""
  if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    p="$(git rev-parse --show-toplevel)/.t3-cr-loop.json"
  fi
  printf 'USER_CONFIG=%s\nUSER_CONFIG_EXISTS=%s\n' "$u" "$([ -f "$u" ] && echo 1 || echo 0)"
  [ -n "$p" ] && printf 'PROJECT_CONFIG=%s\nPROJECT_CONFIG_EXISTS=%s\n' "$p" "$([ -f "$p" ] && echo 1 || echo 0)"
}

cmd_config_set() {
  infile=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "config-set: --file requires a path"; infile="$2"; shift 2 ;;
      *) die "config-set: unknown arg $1" ;;
    esac
  done
  cfg=$(user_config_path)
  mkdir -p "$(dirname "$cfg")" || die "cannot create config dir $(dirname "$cfg")"
  tmp="$cfg.tmp.$$"
  in_tmp="$cfg.in.$$"
  if [ -n "$infile" ]; then
    [ -f "$infile" ] || die "config-set: file not found: $infile"
    cat < "$infile" > "$in_tmp" || { rm -f -- "$in_tmp"; die "cannot copy $infile"; }
  else
    cat > "$in_tmp" || { rm -f "$in_tmp"; die "cannot read config JSON from stdin"; }
  fi
  perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($f, $out) = @ARGV;
    open(my $fh, "<:raw", $f) or die "cannot read $f\n";
    local $/; my $raw = <$fh>; close $fh;
    my $src = eval { Encode::decode("UTF-8", $raw, Encode::FB_CROAK) };
    die "invalid UTF-8 JSON\n" if $@ || !defined $src;

    # Strict recursive-descent JSON parser rejecting duplicate keys & distinguishing types.
    my ($pos, $len) = (0, length($src));
    my $skip_ws = sub { $pos++ while $pos < $len && substr($src, $pos, 1) =~ /[ \t\r\n]/; };
    my ($parse_str, $parse_val);
    $parse_str = sub {
      substr($src, $pos, 1) eq "\"" or die "expected string\n";
      $pos++; my $s = "";
      while ($pos < $len) {
        my $c = substr($src, $pos, 1);
        if ($c eq "\"") { $pos++; return ["str", $s]; }
        if ($c eq "\\") {
          $pos++; $pos < $len or die "unterminated escape\n";
          my $e = substr($src, $pos++, 1);
          if    ($e eq "\"") { $s .= "\""; } elsif ($e eq "\\") { $s .= "\\"; }
          elsif ($e eq "/")  { $s .= "/"; }  elsif ($e eq "b")  { $s .= "\b"; }
          elsif ($e eq "f")  { $s .= "\f"; } elsif ($e eq "n")  { $s .= "\n"; }
          elsif ($e eq "r")  { $s .= "\r"; } elsif ($e eq "t")  { $s .= "\t"; }
          elsif ($e eq "u") {
            $pos + 4 <= $len or die "truncated \\u\n";
            my $hx = substr($src, $pos, 4); $hx =~ /\A[0-9a-fA-F]{4}\z/ or die "bad \\u\n";
            $pos += 4; my $cp = hex($hx);
            if ($cp >= 0xD800 && $cp <= 0xDBFF) {
              ($pos + 6 <= $len && substr($src, $pos, 2) eq "\\u") or die "bad surrogate\n";
              my $hx2 = substr($src, $pos + 2, 4); $hx2 =~ /\A[0-9a-fA-F]{4}\z/ or die "bad surrogate\n";
              my $cp2 = hex($hx2); ($cp2 >= 0xDC00 && $cp2 <= 0xDFFF) or die "bad surrogate\n";
              $pos += 6; $cp = 0x10000 + (($cp - 0xD800) << 10) + ($cp2 - 0xDC00);
            } elsif ($cp >= 0xDC00 && $cp <= 0xDFFF) { die "unpaired low surrogate\n"; }
            $s .= chr($cp);
          } else { die "invalid escape \\$e\n"; }
        } else {
          die "unescaped control char\n" if ord($c) < 0x20;
          $s .= $c; $pos++;
        }
      }
      die "unterminated string\n";
    };
    $parse_val = sub {
      $skip_ws->(); $pos < $len or die "unexpected EOF\n";
      my $c = substr($src, $pos, 1);
      return $parse_str->() if $c eq "\"";
      if ($c eq "{") {
        $pos++; my %o; $skip_ws->();
        if ($pos < $len && substr($src, $pos, 1) eq "}") { $pos++; return ["obj", \%o]; }
        while (1) {
          $skip_ws->();
          ($pos < $len && substr($src, $pos, 1) eq "\"") or die "expected object key\n";
          my $k = $parse_str->()->[1];
          die "duplicate JSON key '\''$k'\''\n" if exists $o{$k};
          $skip_ws->(); ($pos < $len && substr($src, $pos, 1) eq ":") or die "expected :\n";
          $pos++; $o{$k} = $parse_val->();
          $skip_ws->(); $pos < $len or die "unterminated object\n";
          my $sep = substr($src, $pos, 1);
          if ($sep eq "}") { $pos++; return ["obj", \%o]; }
          $sep eq "," or die "expected , or }\n"; $pos++;
        }
      }
      if ($c eq "[") {
        $pos++; my @a; $skip_ws->();
        if ($pos < $len && substr($src, $pos, 1) eq "]") { $pos++; return ["arr", \@a]; }
        while (1) {
          push @a, $parse_val->();
          $skip_ws->(); $pos < $len or die "unterminated array\n";
          my $sep = substr($src, $pos, 1);
          if ($sep eq "]") { $pos++; return ["arr", \@a]; }
          $sep eq "," or die "expected , or ]\n"; $pos++;
        }
      }
      if (substr($src, $pos, 4) eq "true")  { $pos += 4; return ["bool", JSON::PP::true]; }
      if (substr($src, $pos, 5) eq "false") { $pos += 5; return ["bool", JSON::PP::false]; }
      if (substr($src, $pos, 4) eq "null")  { $pos += 4; return ["null", undef]; }
      my $rest = substr($src, $pos);
      if ($rest =~ /\A(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)/) {
        my $ns = $1; $pos += length($ns);
        my $is_int = ($ns =~ /\A-?(?:0|[1-9][0-9]*)\z/) ? 1 : 0;
        return ["num", 0 + $ns, $is_int];
      }
      die "invalid JSON token\n";
    };
    my $unwrap;
    $unwrap = sub {
      my ($n) = @_;
      return $n->[1] if $n->[0] eq "str" || $n->[0] eq "num" || $n->[0] eq "bool" || $n->[0] eq "null";
      return [ map { $unwrap->($_) } @{$n->[1]} ] if $n->[0] eq "arr";
      return { map { $_ => $unwrap->($n->[1]{$_}) } keys %{$n->[1]} };
    };

    my $root = $parse_val->();
    $skip_ws->(); die "trailing content after JSON\n" if $pos < $len;
    die "config root must be object\n" unless $root->[0] eq "obj";
    my $h = $root->[1];
    my %top_ok = map { $_ => 1 } qw(version authorizedProviders defaultReviewer council knobs);
    for my $k (sort keys %$h) { die "unexpected config key '\''$k'\''\n" unless $top_ok{$k}; }
    die "version must be integer 1\n" unless exists $h->{version} && $h->{version}[0] eq "num" && $h->{version}[2] && $h->{version}[1] == 1;
    die "authorizedProviders must be array\n" unless exists $h->{authorizedProviders} && $h->{authorizedProviders}[0] eq "arr";
    for my $ap (@{$h->{authorizedProviders}[1]}) {
      die "authorizedProviders entries must be non-empty strings\n" unless $ap->[0] eq "str" && $ap->[1] =~ /\S/;
    }
    my $chk_rev = sub {
      my ($node, $w) = @_;
      die "$w must be object\n" unless defined $node && $node->[0] eq "obj";
      my $rh = $node->[1];
      my %rok = map { $_ => 1 } qw(providerInstanceId model effortKey effort);
      for my $k (sort keys %$rh) { die "$w has unexpected key '\''$k'\''\n" unless $rok{$k}; }
      for my $k (qw(providerInstanceId model)) {
        die "$w.$k must be non-empty string\n" unless exists $rh->{$k} && $rh->{$k}[0] eq "str" && $rh->{$k}[1] =~ /\S/;
      }
      for my $k (qw(effortKey effort)) {
        die "$w.$k must be string\n" unless exists $rh->{$k} && $rh->{$k}[0] eq "str";
      }
      if (!length($rh->{effortKey}[1]) && length($rh->{effort}[1])) {
        die "$w.effort must be empty when effortKey is empty\n";
      }
    };
    $chk_rev->($h->{defaultReviewer}, "defaultReviewer");
    die "council must be object\n" unless exists $h->{council} && $h->{council}[0] eq "obj";
    my $ch = $h->{council}[1];
    my %cok = map { $_ => 1 } qw(effortMode unifiedEffort reviewers);
    for my $k (sort keys %$ch) { die "council has unexpected key '\''$k'\''\n" unless $cok{$k}; }
    die "council.effortMode must be unified|per-model\n"
      unless exists $ch->{effortMode} && $ch->{effortMode}[0] eq "str" && ($ch->{effortMode}[1] eq "unified" || $ch->{effortMode}[1] eq "per-model");
    my $em = $ch->{effortMode}[1];
    if (exists $ch->{unifiedEffort}) {
      die "council.unifiedEffort must be string\n" unless $ch->{unifiedEffort}[0] eq "str";
    }
    my $ue_str = (exists $ch->{unifiedEffort} && $ch->{unifiedEffort}[0] eq "str") ? $ch->{unifiedEffort}[1] : "";
    die "council.unifiedEffort required when effortMode is unified\n"
      if $em eq "unified" && !length($ue_str);
    die "council.reviewers must be non-empty array\n"
      unless exists $ch->{reviewers} && $ch->{reviewers}[0] eq "arr" && @{$ch->{reviewers}[1]} > 0;
    my $idx = 0;
    for my $rv (@{$ch->{reviewers}[1]}) {
      $idx++;
      $chk_rev->($rv, "council.reviewers[$idx]");
      if ($em eq "unified") {
        my $rh = $rv->[1];
        die "council.reviewers[$idx].effortKey must be non-empty when effortMode is unified\n"
          unless length($rh->{effortKey}[1]);
        if (length($rh->{effort}[1]) && $rh->{effort}[1] ne $ue_str) {
          die "council.reviewers[$idx].effort '\''$rh->{effort}[1]'\'' conflicts with council.unifiedEffort '\''$ue_str'\''\n";
        }
      }
    }
    if (exists $h->{knobs}) {
      die "knobs must be object\n" unless $h->{knobs}[0] eq "obj";
      my $kh = $h->{knobs}[1];
      for my $k (sort keys %$kh) {
        if ($k eq "roundCap" || $k eq "maxStepBacks" || $k eq "maxRounds" || $k eq "maxClassReopens" || $k eq "maxCycles") {
          die "knobs.$k must be non-negative integer\n" unless $kh->{$k}[0] eq "num" && $kh->{$k}[2] && $kh->{$k}[1] >= 0;
        } elsif ($k eq "skipP3" || $k eq "requireRebased" || $k eq "prAutoRebase") {
          my $n = $kh->{$k};
          my $ok_flag = ($n->[0] eq "bool") || ($n->[0] eq "num" && $n->[2] && ($n->[1] == 0 || $n->[1] == 1));
          die "knobs.$k must be boolean or 0/1\n" unless $ok_flag;
        } elsif ($k eq "tier") {
          die "knobs.tier must be high-risk|standard|ui-light\n" unless $kh->{$k}[0] eq "str" && ($kh->{$k}[1] eq "high-risk" || $kh->{$k}[1] eq "standard" || $kh->{$k}[1] eq "ui-light");
        } else {
          die "unknown knob '\''$k'\''\n";
        }
      }
    }

    my $j = $unwrap->($root);
    if ($j->{council}{effortMode} eq "unified") {
      my $ue = $j->{council}{unifiedEffort};
      $_->{effort} = $ue for @{$j->{council}{reviewers}};
    } else {
      delete $j->{council}{unifiedEffort};
    }
    if (ref($j->{knobs}) eq "HASH") {
      for my $bk (qw(skipP3 requireRebased prAutoRebase)) {
        if (exists $j->{knobs}{$bk} && JSON::PP::is_bool($j->{knobs}{$bk})) {
          $j->{knobs}{$bk} = $j->{knobs}{$bk} ? 1 : 0;
        }
      }
    }
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh JSON::PP->new->utf8->pretty->canonical->encode($j);
    close $oh or die "cannot close $out\n";
  ' -- "$in_tmp" "$tmp" || { rm -f "$in_tmp" "$tmp"; die "config-set: invalid config JSON"; }
  rm -f "$in_tmp"
  chmod 0600 "$tmp" || { rm -f "$tmp"; die "config-set: cannot chmod $tmp"; }
  mv "$tmp" "$cfg" || { rm -f "$tmp"; die "config-set: failed to write $cfg"; }
  printf 'CONFIG_SAVED=%s\n' "$cfg"
}

cmd_config_authorize_provider() {
  prov="${1:-}"
  [ -n "$prov" ] || die "config-authorize-provider: providerInstanceId required"
  cfg=$(user_config_path)
  [ -f "$cfg" ] || die "config-authorize-provider: user config missing ($cfg) — run first-time setup first"
  tmp="$cfg.tmp.$$"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($f, $out, $p) = @ARGV;
    open(my $fh, "<:raw", $f) or die "cannot read $f\n";
    local $/; my $raw = <$fh>; close $fh;
    my $j = JSON::PP->new->utf8->decode($raw);
    $j->{authorizedProviders} ||= [];
    my %seen = map { $_ => 1 } @{$j->{authorizedProviders}};
    push @{$j->{authorizedProviders}}, $p unless $seen{$p};
    @{$j->{authorizedProviders}} = sort @{$j->{authorizedProviders}};
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh JSON::PP->new->utf8->pretty->canonical->encode($j);
    close $oh or die "cannot close $out\n";
  ' -- "$cfg" "$tmp" "$prov" || { rm -f "$tmp"; die "failed to update authorizedProviders"; }
  chmod 0600 "$tmp" || { rm -f "$tmp"; die "failed to chmod $tmp"; }
  mv "$tmp" "$cfg" || { rm -f "$tmp"; die "failed to replace $cfg"; }
  printf 'AUTHORIZED_PROVIDER=%s\n' "$prov"
}

cmd_config_show() {
  caps_file=""; ov_model=""; ov_effort=""; ov_council=""; ov_single=""
  ignore_proj=0; ignore_proj_set=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --capabilities) [ $# -ge 2 ] || die "config-show: --capabilities requires a file"; caps_file="$2"; shift 2 ;;
      --override-model) [ $# -ge 2 ] || die "config-show: --override-model requires a value"; ov_model="$2"; shift 2 ;;
      --override-effort) [ $# -ge 2 ] || die "config-show: --override-effort requires a value"; ov_effort="$2"; shift 2 ;;
      --override-council) [ $# -ge 2 ] || die "config-show: --override-council requires a value"; ov_council="$2"; shift 2 ;;
      --single) [ $# -ge 2 ] || die "config-show: --single requires a value"; ov_single="$2"; shift 2 ;;
      --ignore-project-config) ignore_proj=1; ignore_proj_set=1; shift ;;
      --use-project-config) ignore_proj=0; ignore_proj_set=1; shift ;;
      *) die "config-show: unknown arg $1" ;;
    esac
  done
  if [ "$ignore_proj_set" -eq 0 ]; then
    if [ "${T3_CR_IGNORE_PROJECT_CONFIG:-0}" = "1" ]; then
      ignore_proj=1
    elif git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      _cs_cd=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _cs_cd=""
      case "$_cs_cd" in
        /*) ;;
        *) _cs_cd=$(git rev-parse --git-common-dir 2>/dev/null); case "$_cs_cd" in /*) ;; '') ;; *) _cs_cd="$(pwd -P)/$_cs_cd" ;; esac ;;
      esac
      _cs_br=$(git branch --show-current 2>/dev/null)
      if [ -n "$_cs_cd" ] && [ -n "$_cs_br" ]; then
        _cs_cd=$(cd "$_cs_cd" && pwd -P 2>/dev/null)
        _cs_bk=$(branch_state_key "$_cs_br")
        _cs_sf="$_cs_cd/t3-cr-loop/$_cs_bk/state"
        if [ -f "$_cs_sf" ] && [ ! -L "$_cs_sf" ]; then
          _cs_owner=$(sed -n 's/^branch=//p' "$_cs_sf" | tail -n 1)
          if [ "$_cs_owner" = "$_cs_br" ] && [ "$(sed -n 's/^ignore_project_config=//p' "$_cs_sf" | tail -n 1)" = "1" ]; then
            ignore_proj=1
          fi
        fi
      fi
    fi
  fi
  ucfg=$(user_config_path)
  pcfg_disk=""
  if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    cand="$(git rev-parse --show-toplevel)/.t3-cr-loop.json"
    [ -f "$cand" ] && pcfg_disk="$cand"
  fi
  pcfg=""
  [ "$ignore_proj" -eq 0 ] && pcfg="$pcfg_disk"
  if [ ! -f "$ucfg" ]; then
    printf 'CONFIGURED=0\nUSER_CONFIG=%s\n' "$ucfg"
    [ -n "$pcfg" ] && printf 'PROJECT_CONFIG=%s\n' "$pcfg"
    [ "$ignore_proj" -eq 1 ] && [ -n "$pcfg_disk" ] && printf 'PROJECT_CONFIG_IGNORED=1\n'
    return 0
  fi
  perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($ucfg, $pcfg, $pcfg_disk, $ignore_proj, $caps_file, $ov_model, $ov_effort, $ov_council, $ov_single) = @ARGV;
    my $J = JSON::PP->new->utf8;

    sub parse_strict_json_file {
      my ($path) = @_;
      open(my $fh, "<:raw", $path) or die "cannot read $path\n";
      local $/; my $raw = <$fh>; close $fh;
      my $src = eval { Encode::decode("UTF-8", $raw, Encode::FB_CROAK) };
      die "invalid UTF-8 JSON in $path\n" if $@ || !defined $src;
      my ($pos, $len) = (0, length($src));
      my $skip_ws = sub { $pos++ while $pos < $len && substr($src, $pos, 1) =~ /[ \t\r\n]/; };
      my ($p_str, $p_val);
      $p_str = sub {
        substr($src, $pos, 1) eq "\"" or die "expected string in $path\n";
        $pos++; my $s = "";
        while ($pos < $len) {
          my $c = substr($src, $pos, 1);
          if ($c eq "\"") { $pos++; return ["str", $s]; }
          if ($c eq "\\") {
            $pos++; $pos < $len or die "unterminated escape in $path\n";
            my $e = substr($src, $pos++, 1);
            if    ($e eq "\"") { $s .= "\""; } elsif ($e eq "\\") { $s .= "\\"; }
            elsif ($e eq "/")  { $s .= "/"; }  elsif ($e eq "b")  { $s .= "\b"; }
            elsif ($e eq "f")  { $s .= "\f"; } elsif ($e eq "n")  { $s .= "\n"; }
            elsif ($e eq "r")  { $s .= "\r"; } elsif ($e eq "t")  { $s .= "\t"; }
            elsif ($e eq "u") {
              $pos + 4 <= $len or die "truncated \\u in $path\n";
              my $hx = substr($src, $pos, 4); $hx =~ /\A[0-9a-fA-F]{4}\z/ or die "bad \\u in $path\n";
              $pos += 4; my $cp = hex($hx);
              if ($cp >= 0xD800 && $cp <= 0xDBFF) {
                ($pos + 6 <= $len && substr($src, $pos, 2) eq "\\u") or die "bad surrogate in $path\n";
                my $hx2 = substr($src, $pos + 2, 4); $hx2 =~ /\A[0-9a-fA-F]{4}\z/ or die "bad surrogate in $path\n";
                my $cp2 = hex($hx2); ($cp2 >= 0xDC00 && $cp2 <= 0xDFFF) or die "bad surrogate in $path\n";
                $pos += 6; $cp = 0x10000 + (($cp - 0xD800) << 10) + ($cp2 - 0xDC00);
              } elsif ($cp >= 0xDC00 && $cp <= 0xDFFF) { die "unpaired low surrogate in $path\n"; }
              $s .= chr($cp);
            } else { die "invalid escape \\$e in $path\n"; }
          } else {
            die "unescaped control char in $path\n" if ord($c) < 0x20;
            $s .= $c; $pos++;
          }
        }
        die "unterminated string in $path\n";
      };
      $p_val = sub {
        $skip_ws->(); $pos < $len or die "unexpected EOF in $path\n";
        my $c = substr($src, $pos, 1);
        return $p_str->() if $c eq "\"";
        if ($c eq "{") {
          $pos++; my %o; $skip_ws->();
          if ($pos < $len && substr($src, $pos, 1) eq "}") { $pos++; return ["obj", \%o]; }
          while (1) {
            $skip_ws->();
            ($pos < $len && substr($src, $pos, 1) eq "\"") or die "expected key in $path\n";
            my $k = $p_str->()->[1];
            die "duplicate JSON key '\''$k'\'' in $path\n" if exists $o{$k};
            $skip_ws->(); ($pos < $len && substr($src, $pos, 1) eq ":") or die "expected : in $path\n";
            $pos++; $o{$k} = $p_val->();
            $skip_ws->(); $pos < $len or die "unterminated object in $path\n";
            my $sep = substr($src, $pos, 1);
            if ($sep eq "}") { $pos++; return ["obj", \%o]; }
            $sep eq "," or die "expected , or } in $path\n"; $pos++;
          }
        }
        if ($c eq "[") {
          $pos++; my @a; $skip_ws->();
          if ($pos < $len && substr($src, $pos, 1) eq "]") { $pos++; return ["arr", \@a]; }
          while (1) {
            push @a, $p_val->();
            $skip_ws->(); $pos < $len or die "unterminated array in $path\n";
            my $sep = substr($src, $pos, 1);
            if ($sep eq "]") { $pos++; return ["arr", \@a]; }
            $sep eq "," or die "expected , or ] in $path\n"; $pos++;
          }
        }
        if (substr($src, $pos, 4) eq "true")  { $pos += 4; return ["bool", JSON::PP::true]; }
        if (substr($src, $pos, 5) eq "false") { $pos += 5; return ["bool", JSON::PP::false]; }
        if (substr($src, $pos, 4) eq "null")  { $pos += 4; return ["null", undef]; }
        my $rest = substr($src, $pos);
        if ($rest =~ /\A(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)/) {
          my $ns = $1; $pos += length($ns);
          my $is_int = ($ns =~ /\A-?(?:0|[1-9][0-9]*)\z/) ? 1 : 0;
          return ["num", 0 + $ns, $is_int];
        }
        die "invalid JSON in $path\n";
      };
      my $root = $p_val->();
      $skip_ws->(); die "trailing content in $path\n" if $pos < $len;
      return $root;
    }

    my $unwrap;
    $unwrap = sub {
      my ($n) = @_;
      return $n->[1] if $n->[0] eq "str" || $n->[0] eq "num" || $n->[0] eq "bool" || $n->[0] eq "null";
      return [ map { $unwrap->($_) } @{$n->[1]} ] if $n->[0] eq "arr";
      return { map { $_ => $unwrap->($n->[1]{$_}) } keys %{$n->[1]} };
    };

    my @errors;
    my $validate_cfg_typed = sub {
      my ($node, $is_proj, $prefix) = @_;
      unless (defined $node && $node->[0] eq "obj") { push @errors, "$prefix root must be JSON object"; return; }
      my $h = $node->[1];
      my %allowed = map { $_ => 1 } ($is_proj ? qw(version defaultReviewer council knobs) : qw(version authorizedProviders defaultReviewer council knobs));
      for my $k (sort keys %$h) {
        if ($is_proj && $k eq "authorizedProviders") {
          push @errors, "$prefix MUST NOT contain '\''authorizedProviders'\''";
        } elsif (!$allowed{$k}) {
          push @errors, "$prefix unexpected property '\''$k'\''";
        }
      }
      if (!$is_proj) {
        for my $rk (qw(version authorizedProviders defaultReviewer council)) {
          push @errors, "$prefix missing required key '\''$rk'\''" unless exists $h->{$rk};
        }
      }
      if (exists $h->{version} && ($h->{version}[0] ne "num" || !$h->{version}[2] || $h->{version}[1] != 1)) {
        push @errors, "$prefix version must be integer 1";
      }
      if (!$is_proj && exists $h->{authorizedProviders}) {
        if ($h->{authorizedProviders}[0] ne "arr") { push @errors, "$prefix authorizedProviders must be array"; }
        else {
          for my $el (@{$h->{authorizedProviders}[1]}) {
            push @errors, "$prefix authorizedProviders entry must be non-empty string" unless $el->[0] eq "str" && $el->[1] =~ /\S/;
          }
        }
      }
      my $chk_r = sub {
        my ($n, $lbl) = @_;
        unless ($n && $n->[0] eq "obj") { push @errors, "$prefix $lbl must be object"; return; }
        my $rh = $n->[1];
        my %ok = map { $_ => 1 } qw(providerInstanceId model effortKey effort);
        for my $k (sort keys %$rh) { push @errors, "$prefix $lbl unexpected property '\''$k'\''" unless $ok{$k}; }
        for my $k (qw(providerInstanceId model)) {
          push @errors, "$prefix $lbl.$k must be non-empty string" unless exists $rh->{$k} && $rh->{$k}[0] eq "str" && $rh->{$k}[1] =~ /\S/;
        }
        for my $k (qw(effortKey effort)) {
          push @errors, "$prefix $lbl.$k must be string" unless exists $rh->{$k} && $rh->{$k}[0] eq "str";
        }
        if (exists $rh->{effortKey} && $rh->{effortKey}[0] eq "str" && !length($rh->{effortKey}[1]) &&
            exists $rh->{effort} && $rh->{effort}[0] eq "str" && length($rh->{effort}[1])) {
          push @errors, "$prefix $lbl.effort must be empty when effortKey is empty";
        }
      };
      $chk_r->($h->{defaultReviewer}, "defaultReviewer") if exists $h->{defaultReviewer};
      if (exists $h->{council}) {
        if ($h->{council}[0] ne "obj") { push @errors, "$prefix council must be object"; }
        else {
          my $ch = $h->{council}[1];
          my %cok = map { $_ => 1 } qw(effortMode unifiedEffort reviewers);
          for my $k (sort keys %$ch) { push @errors, "$prefix council unexpected property '\''$k'\''" unless $cok{$k}; }
          if (!exists $ch->{effortMode} || $ch->{effortMode}[0] ne "str" || ($ch->{effortMode}[1] ne "unified" && $ch->{effortMode}[1] ne "per-model")) {
            push @errors, "$prefix council.effortMode must be unified|per-model";
          }
          if (exists $ch->{unifiedEffort} && $ch->{unifiedEffort}[0] ne "str") {
            push @errors, "$prefix council.unifiedEffort must be string";
          }
          my $is_unif = (exists $ch->{effortMode} && $ch->{effortMode}[0] eq "str" && $ch->{effortMode}[1] eq "unified") ? 1 : 0;
          my $ue_val  = (exists $ch->{unifiedEffort} && $ch->{unifiedEffort}[0] eq "str") ? $ch->{unifiedEffort}[1] : "";
          if ($is_unif && !length($ue_val)) {
            push @errors, "$prefix council.unifiedEffort required when effortMode is unified";
          }
          if (!exists $ch->{reviewers} || $ch->{reviewers}[0] ne "arr" || !@{$ch->{reviewers}[1]}) {
            push @errors, "$prefix council.reviewers must be non-empty array";
          } else {
            my $i = 0;
            for my $rv (@{$ch->{reviewers}[1]}) {
              $i++;
              $chk_r->($rv, "council.reviewers[$i]");
              if ($is_unif && $rv && $rv->[0] eq "obj") {
                my $rh = $rv->[1];
                if (exists $rh->{effortKey} && $rh->{effortKey}[0] eq "str" && !length($rh->{effortKey}[1])) {
                  push @errors, "$prefix council.reviewers[$i].effortKey must be non-empty when effortMode is unified";
                }
                if (length($ue_val) && exists $rh->{effort} && $rh->{effort}[0] eq "str" && length($rh->{effort}[1]) && $rh->{effort}[1] ne $ue_val) {
                  push @errors, "$prefix council.reviewers[$i].effort '\''$rh->{effort}[1]'\'' conflicts with unifiedEffort '\''$ue_val'\''";
                }
              }
            }
          }
        }
      }
      if (exists $h->{knobs}) {
        if ($h->{knobs}[0] ne "obj") { push @errors, "$prefix knobs must be object"; }
        else {
          my $kh = $h->{knobs}[1];
          for my $k (sort keys %$kh) {
            if ($k eq "roundCap" || $k eq "maxStepBacks" || $k eq "maxRounds" || $k eq "maxClassReopens" || $k eq "maxCycles") {
              push @errors, "$prefix knobs.$k must be non-negative integer" unless $kh->{$k}[0] eq "num" && $kh->{$k}[2] && $kh->{$k}[1] >= 0;
            } elsif ($k eq "skipP3" || $k eq "requireRebased" || $k eq "prAutoRebase") {
              my $n = $kh->{$k};
              my $ok_flag = ($n->[0] eq "bool") || ($n->[0] eq "num" && $n->[2] && ($n->[1] == 0 || $n->[1] == 1));
              push @errors, "$prefix knobs.$k must be boolean or 0/1" unless $ok_flag;
            } elsif ($k eq "tier") {
              push @errors, "$prefix knobs.tier must be high-risk|standard|ui-light"
                unless $kh->{$k}[0] eq "str" && ($kh->{$k}[1] eq "high-risk" || $kh->{$k}[1] eq "standard" || $kh->{$k}[1] eq "ui-light");
            } else {
              push @errors, "$prefix unknown knob '\''$k'\''";
            }
          }
        }
      }
    };

    my $u_typed = eval { parse_strict_json_file($ucfg) };
    if ($@) { chomp $@; print "CONFIGURED=1\nCONFIG_VALID=0\nCONFIG_ERROR=$@\n"; exit 3; }
    $validate_cfg_typed->($u_typed, 0, "user config:");
    my $p_typed;
    if (length $pcfg && -f $pcfg) {
      $p_typed = eval { parse_strict_json_file($pcfg) };
      if ($@) { chomp $@; print "CONFIGURED=1\nCONFIG_VALID=0\nCONFIG_ERROR=$@\n"; exit 3; }
      $validate_cfg_typed->($p_typed, 1, "project config:");
    }
    if (@errors) {
      print "CONFIGURED=1\nCONFIG_VALID=0\n";
      print "CONFIG_ERROR=$_\n" for @errors;
      exit 3;
    }

    my $u = $unwrap->($u_typed);
    my $p = $p_typed ? $unwrap->($p_typed) : undef;
    my %auth = map { $_ => 1 } @{$u->{authorizedProviders} || []};

    if (length($ov_single) && (length($ov_model) || length($ov_council))) {
      push @errors, "--single conflicts with --override-model and --override-council";
    }

    my $def = { %{$u->{defaultReviewer}} };
    my $council = {
      effortMode => $u->{council}{effortMode},
      (defined($u->{council}{unifiedEffort}) && length($u->{council}{unifiedEffort}) ? (unifiedEffort => $u->{council}{unifiedEffort}) : ()),
      reviewers  => [ map { { %$_ } } @{$u->{council}{reviewers}} ],
    };
    my $knobs = { %{$u->{knobs} || {}} };

    my $proj_overrode = 0;
    my %proj_providers;
    if ($p) {
      if ($p->{defaultReviewer}) {
        $proj_overrode = 1;
        $def = { %{$p->{defaultReviewer}} };
        $proj_providers{$def->{providerInstanceId}} = 1;
      }
      if ($p->{council}) {
        $proj_overrode = 1;
        $council = {
          effortMode => $p->{council}{effortMode},
          (defined($p->{council}{unifiedEffort}) && length($p->{council}{unifiedEffort}) ? (unifiedEffort => $p->{council}{unifiedEffort}) : ()),
          reviewers  => [ map { { %$_ } } @{$p->{council}{reviewers}} ],
        };
        $proj_providers{$_->{providerInstanceId}} = 1 for @{$council->{reviewers}};
      }
      if ($p->{knobs} && ref $p->{knobs} eq "HASH") {
        $proj_overrode = 1;
        for my $k (keys %{$p->{knobs}}) { $knobs->{$k} = $p->{knobs}{$k}; }
      }
    }

    # Build live capability lookup if provided.
    my (%cap_prov, %cap_model);
    my $caps_loaded = 0;
    my $inherited_pid = "";
    if (length $caps_file) {
      my $caps = eval {
        open(my $cfh, "<:raw", $caps_file) or die "cannot read $caps_file\n";
        local $/; my $cr = <$cfh>; close $cfh;
        $J->decode($cr);
      };
      if ($@ || ref $caps ne "HASH" || (exists $caps->{providers} && ref $caps->{providers} ne "ARRAY")) {
        push @errors, "cannot parse --capabilities JSON: $caps_file";
      } else {
        $caps_loaded = 1;
        $inherited_pid = $caps->{inheritedProviderInstanceId} // "";
        for my $pr (@{$caps->{providers} || []}) {
          my $pid = $pr->{providerInstanceId} // next;
          $cap_prov{$pid} = $pr;
          for my $m (@{$pr->{models} || []}) {
            my $mid = $m->{id} // next;
            my ($ek, $evals, $edef) = ("", [], "");
            for my $o (@{$m->{options} || []}) {
              if (($o->{id} // "") =~ /\A(thought_level|effort|reasoningEffort)\z/) {
                $ek = $o->{id};
                $evals = $o->{values} || [];
                $edef = $o->{default} // "";
                last;
              }
            }
            $cap_model{"$pid/$mid"} = {
              providerInstanceId           => $pid,
              driverKind                   => $pr->{driverKind} // $pid,
              model                        => $mid,
              canRunChildTask              => $pr->{canRunChildTask} ? 1 : 0,
              canRunCrossProviderChildTask => defined($pr->{canRunCrossProviderChildTask})
                ? ($pr->{canRunCrossProviderChildTask} ? 1 : 0)
                : ($pr->{canRunChildTask} ? 1 : 0),
              effortKey                    => $ek,
              effortValues                 => $evals,
              effortDefault                => $edef,
            };
          }
        }
      }
    }

    my $parse_spec = sub {
      my ($spec, $fallback_effort, $label) = @_;
      my ($left, $inline_eff) = split(/:/, $spec, 2);
      my $has_inline = (defined $inline_eff && length $inline_eff) ? 1 : 0;
      my $eff = $has_inline ? $inline_eff : ($fallback_effort // "");
      my ($pid, $mid);
      if ($left =~ m{\A([^/]+)/(.+)\z}) { ($pid, $mid) = ($1, $2); }
      else {
        $mid = $left;
        my @hits = grep { $cap_model{$_}{model} eq $mid && $cap_model{$_}{canRunChildTask} } sort keys %cap_model;
        if (@hits == 1) { $pid = $cap_model{$hits[0]}{providerInstanceId}; }
        elsif (@hits > 1) { push @errors, "$label ambiguous model id '\''$mid'\'' across providers — specify providerInstanceId/model"; return (undef, 0); }
        else { push @errors, "$label cannot resolve provider for model '\''$mid'\'' (specify providerInstanceId/model or pass --capabilities)"; return (undef, 0); }
      }
      my $ek = (exists $cap_model{"$pid/$mid"}) ? $cap_model{"$pid/$mid"}{effortKey} : "";
      return ({ providerInstanceId => $pid, model => $mid, effortKey => $ek, effort => $eff }, $has_inline);
    };

    my %user_override_providers;
    if (length $ov_single) {
      my ($r) = $parse_spec->($ov_single, $ov_effort, "single");
      if ($r) {
        $def = { %$r };
        $council = { effortMode => "per-model", reviewers => [ { %$r } ] };
        $user_override_providers{$r->{providerInstanceId}} = 1;
      }
    } else {
      if (length $ov_model) {
        my ($r) = $parse_spec->($ov_model, (length $ov_effort ? $ov_effort : $def->{effort}), "model");
        if ($r) {
          $def = $r;
          $user_override_providers{$r->{providerInstanceId}} = 1;
        }
      } elsif (length $ov_effort) {
        $def->{effort} = $ov_effort;
      }
      if (length $ov_council) {
        my (@revs, $any_inline);
        $any_inline = 0;
        for my $tok (split(/,/, $ov_council)) {
          $tok =~ s/^\s+|\s+$//g;
          next unless length $tok;
          my ($rv, $hi) = $parse_spec->($tok, $ov_effort, "council");
          next unless $rv;
          $any_inline = 1 if $hi;
          $user_override_providers{$rv->{providerInstanceId}} = 1;
          push @revs, $rv;
        }
        if (!@revs) { push @errors, "--override-council produced no reviewers"; }
        else {
          my $emode = (!$any_inline && length($ov_effort)) ? "unified" : "per-model";
          $council = {
            effortMode => $emode,
            ($emode eq "unified" ? (unifiedEffort => $ov_effort) : ()),
            reviewers  => \@revs,
          };
        }
      } elsif (length($ov_effort) && !length($ov_model) && ($council->{effortMode} // "") eq "unified") {
        $council->{unifiedEffort} = $ov_effort;
      }
    }

    # Actively apply unifiedEffort onto EVERY council reviewer!
    if (($council->{effortMode} // "") eq "unified") {
      my $ue = $council->{unifiedEffort} // "";
      if (!length $ue) {
        push @errors, "council has effortMode=unified without unifiedEffort";
      } else {
        $_->{effort} = $ue for @{$council->{reviewers}};
      }
    }

    # Validate against live capabilities if supplied (even if providers/models list is empty!).
    if ($caps_loaded) {
      my $check_one = sub {
        my ($rv, $label) = @_;
        my $key = "$rv->{providerInstanceId}/$rv->{model}";
        my $cm = $cap_model{$key};
        if (!$cm) { push @errors, "$label model $key not found in capabilities (use orchestrator_capabilities search if omitted)"; return; }
        if (!$cm->{canRunChildTask}) { push @errors, "$label provider $rv->{providerInstanceId} is disabled or cannot run child tasks"; return; }
        if (length($inherited_pid) && $rv->{providerInstanceId} ne $inherited_pid && !$cm->{canRunCrossProviderChildTask}) {
          push @errors, "$label provider $rv->{providerInstanceId} cannot run cross-provider child tasks from '\''$inherited_pid'\''";
          return;
        }
        $rv->{effortKey}  = $cm->{effortKey};
        $rv->{driverKind} = $cm->{driverKind};
        if (length $rv->{effortKey}) {
          $rv->{effort} = $cm->{effortDefault} if !length($rv->{effort} // "");
          my %okv = map { $_ => 1 } @{$cm->{effortValues}};
          if (!$okv{$rv->{effort}}) {
            push @errors, "$label effort '\''$rv->{effort}'\'' invalid for $key ($rv->{effortKey} allows: " . join(",", @{$cm->{effortValues}}) . ")";
          }
        } elsif (length($rv->{effort} // "")) {
          push @errors, "$label model $key does not support effort options (got effort '\''$rv->{effort}'\'')";
        }
      };
      $check_one->($def, "defaultReviewer");
      my $ci = 0;
      for my $rv (@{$council->{reviewers}}) { $ci++; $check_one->($rv, "council[$ci]"); }
      if (($council->{effortMode} // "") eq "unified" && length($council->{unifiedEffort} // "")) {
        my $ue = $council->{unifiedEffort};
        for my $rv (@{$council->{reviewers}}) {
          my $cm = $cap_model{"$rv->{providerInstanceId}/$rv->{model}"} or next;
          my %okv = map { $_ => 1 } @{$cm->{effortValues}};
          if (!$okv{$ue}) {
            push @errors, "unified effort '\''$ue'\'' is not in the intersection supported by $rv->{providerInstanceId}/$rv->{model}";
          }
        }
      }
    }

    if (@errors) {
      print "CONFIGURED=1\nCONFIG_VALID=0\n";
      print "CONFIG_ERROR=$_\n" for @errors;
      exit 3;
    }

    # Compute unauthorized project-introduced providers AFTER per-call overrides!
    my %effective_pids;
    $effective_pids{$def->{providerInstanceId}} = 1;
    $effective_pids{$_->{providerInstanceId}} = 1 for @{$council->{reviewers}};
    my @unauth = sort grep { $proj_providers{$_} && !$auth{$_} && !$user_override_providers{$_} } keys %effective_pids;

    sub opts_json {
      my ($rv) = @_;
      return "{}" unless length($rv->{effortKey} // "") && length($rv->{effort} // "");
      return $J->encode({ $rv->{effortKey} => $rv->{effort} });
    }

    print "CONFIGURED=1\nCONFIG_VALID=1\n";
    print "USER_CONFIG=$ucfg\n";
    print "PROJECT_CONFIG=$pcfg\n" if length $pcfg;
    print "PROJECT_CONFIG_IGNORED=1\n" if $ignore_proj && length $pcfg_disk;
    print "PROJECT_OVERRIDDEN=$proj_overrode\n";
    print "NEEDS_PROVIDER_AUTH=" . (@unauth ? 1 : 0) . "\n";
    print "UNAUTHORIZED_PROVIDERS=" . join(",", @unauth) . "\n" if @unauth;
    print "DEFAULT_PROVIDER=$def->{providerInstanceId}\n";
    print "DEFAULT_MODEL=$def->{model}\n";
    print "DEFAULT_EFFORT_KEY=$def->{effortKey}\n";
    print "DEFAULT_EFFORT=$def->{effort}\n";
    print "DEFAULT_OPTIONS_JSON=" . opts_json($def) . "\n";
    print "COUNCIL_EFFORT_MODE=$council->{effortMode}\n";
    print "COUNCIL_COUNT=" . scalar(@{$council->{reviewers}}) . "\n";
    my $idx = 0;
    for my $rv (@{$council->{reviewers}}) {
      $idx++;
      printf "COUNCIL_SLOT_%d=%s|%s|%s|%s|%s\n",
        $idx, $rv->{providerInstanceId}, $rv->{model}, $rv->{effortKey}, $rv->{effort}, opts_json($rv);
    }
    for my $k (sort keys %$knobs) {
      my $val = $knobs->{$k};
      $val = ($val ? 1 : 0) if JSON::PP::is_bool($val);
      print "KNOB_$k=$val\n";
    }
  ' -- "$ucfg" "$pcfg" "$pcfg_disk" "$ignore_proj" "$caps_file" "$ov_model" "$ov_effort" "$ov_council" "$ov_single"
}

# ------------------------------------------------------------- snapshots ----

validate_round_dir() {
  raw="$1"
  [ -d "$raw" ] || die "round dir not found: $raw"
  canon=$(cd "$raw" && pwd -P) || die "cannot resolve round dir: $raw"
  rounds_root="$STATE_DIR/rounds"
  [ -d "$rounds_root" ] || die "rounds dir missing: $rounds_root"
  rounds_canon=$(cd "$rounds_root" && pwd -P) || die "cannot resolve rounds dir"
  case "$canon" in
    "$rounds_canon/"*)
      rel="${canon#"$rounds_canon/"}"
      case "$rel" in */*) die "round dir must be a direct child of $rounds_canon: $canon" ;; esac
      ;;
    *) die "round dir does not belong to branch '$BRANCH': $canon" ;;
  esac
  printf '%s\n' "$canon"
}

mget() { sed -n "s/^$2=//p" "$1/meta" | tail -n 1; }

head_moves() {
  tmp=$(mktemp "${TMPDIR:-/tmp}/t3cr-hm.XXXXXX") || return 1
  if ! git -C "$ROOT" reflog show --format=%H HEAD > "$tmp" 2>/dev/null; then
    rm -f "$tmp"; return 1
  fi
  cnt=$(wc -l < "$tmp" | tr -d ' ')
  rm -f "$tmp"
  is_uint "$cnt" || return 1
  printf '%s\n' "$cnt"
}

tree_fp_v2() {
  tdiff=$(mktemp "${TMPDIR:-/tmp}/t3cr-tf2d.XXXXXX") || return 1
  tidx=$(mktemp "${TMPDIR:-/tmp}/t3cr-tf2i.XXXXXX") || { rm -f "$tdiff"; return 1; }
  twt=$(mktemp "${TMPDIR:-/tmp}/t3cr-tf2w.XXXXXX") || { rm -f "$tdiff" "$tidx"; return 1; }
  tuntr=$(mktemp "${TMPDIR:-/tmp}/t3cr-tf2u.XXXXXX") || { rm -f "$tdiff" "$tidx" "$twt"; return 1; }
  tstage=$(mktemp "${TMPDIR:-/tmp}/t3cr-tf2s.XXXXXX") || { rm -f "$tdiff" "$tidx" "$twt" "$tuntr"; return 1; }
  tman=$(mktemp "${TMPDIR:-/tmp}/t3cr-tf2m.XXXXXX") || { rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage"; return 1; }
  if ! git -C "$ROOT" diff HEAD --no-relative --no-ext-diff --no-textconv --ignore-submodules=none --binary > "$tdiff" 2>/dev/null; then
    rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1
  fi
  if ! git -C "$ROOT" diff --cached --no-relative --no-ext-diff --no-textconv --ignore-submodules=none --binary > "$tidx" 2>/dev/null; then
    rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1
  fi
  if ! git -C "$ROOT" diff --no-relative --no-ext-diff --no-textconv --ignore-submodules=none --binary > "$twt" 2>/dev/null; then
    rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1
  fi
  dh=$(git -C "$ROOT" hash-object --stdin < "$tdiff" 2>/dev/null) || { rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1; }
  ih=$(git -C "$ROOT" hash-object --stdin < "$tidx" 2>/dev/null) || { rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1; }
  wh=$(git -C "$ROOT" hash-object --stdin < "$twt" 2>/dev/null) || { rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1; }
  if ! git -C "$ROOT" ls-files --others --exclude-standard -z > "$tuntr" 2>/dev/null; then
    rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1
  fi
  if ! git -C "$ROOT" ls-files --stage -z > "$tstage" 2>/dev/null; then
    rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1
  fi
  perl -MDigest::SHA=sha256_hex -e '
    use strict; use warnings;
    my ($root, $dh, $ih, $wh, $untr_file, $stage_file, $man_file) = @ARGV;

    sub run_git_raw {
      my ($dir, @args) = @_;
      my $pid = open(my $ph, "-|");
      return (1, "") unless defined $pid;
      if ($pid == 0) {
        open(STDERR, ">", "/dev/null");
        exec("git", "-C", $dir, @args) or exit 127;
      }
      binmode($ph, ":raw");
      local $/;
      my $out = <$ph>;
      my $closed = close $ph;
      my $st = $?;
      my $rc = (!$closed && $st == 0) ? 1 : (!defined($st) || $st == -1) ? 127 : ($st & 127) ? (128 + ($st & 127)) : ($st >> 8);
      return ($rc, defined $out ? $out : "");
    }

    sub hash_file_raw {
      my ($f) = @_;
      open(my $fh, "<:raw", $f) or exit 1;
      my $ctx = Digest::SHA->new(256);
      $ctx->addfile($fh);
      close $fh or exit 1;
      return $ctx->hexdigest;
    }

    my $hash_git_repo;
    $hash_git_repo = sub {
      my ($dir, $depth) = @_;
      exit 1 if $depth > 8;
      my ($rc_h, $sh) = run_git_raw($dir, "rev-parse", "--verify", "--quiet", "HEAD");
      $sh =~ s/\s+//g;
      if ($rc_h == 0 && $sh =~ /\A[0-9a-f]{40,64}\z/) {
        # valid committed HEAD
      } elsif ($rc_h == 1 && !length $sh) {
        my ($rc_sym, $sym) = run_git_raw($dir, "symbolic-ref", "-q", "HEAD");
        $sym =~ s/\s+//g;
        exit 1 unless $rc_sym == 0 && $sym =~ m{\Arefs/heads/.+\z};
        my ($rc_sr, $sr_out) = run_git_raw($dir, "show-ref", "--verify", "--quiet", $sym);
        exit 1 unless $rc_sr == 1 && !length $sr_out;
        $sh = "UNBORN";
      } else {
        exit 1;
      }
      my $ctx = Digest::SHA->new(256);
      $ctx->add("head\0$sh\0");
      if ($sh ne "UNBORN") {
        my ($rc_d, $d_out) = run_git_raw($dir, "diff", "HEAD", "--no-relative", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--binary");
        exit 1 unless $rc_d == 0;
        $ctx->add("diff_head\0" . sha256_hex($d_out) . "\0");
        my ($rc_c, $c_out) = run_git_raw($dir, "diff", "--cached", "--no-relative", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--binary");
        exit 1 unless $rc_c == 0;
        $ctx->add("diff_cached\0" . sha256_hex($c_out) . "\0");
      } else {
        my ($rc_st, $st_out) = run_git_raw($dir, "ls-files", "--stage", "-z");
        exit 1 unless $rc_st == 0;
        $ctx->add("stage_unborn\0" . sha256_hex($st_out) . "\0");
      }
      my ($rc_w, $w_out) = run_git_raw($dir, "diff", "--no-relative", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--binary");
      exit 1 unless $rc_w == 0;
      $ctx->add("diff_wt\0" . sha256_hex($w_out) . "\0");

      my ($rc_u, $u_out) = run_git_raw($dir, "ls-files", "--others", "--exclude-standard", "-z");
      exit 1 unless $rc_u == 0;
      for my $up (sort grep { length $_ } split(/\0/, $u_out)) {
        my $ufull = "$dir/$up";
        if (-l $ufull) {
          my $tgt = readlink($ufull); defined $tgt or exit 1;
          $ctx->add("ul\0$up\0$tgt\0");
        } elsif (-f $ufull) {
          my $ex = (-x $ufull) ? "x" : "f";
          $ctx->add("uf\0$ex\0$up\0" . hash_file_raw($ufull) . "\0");
        } elsif (-d $ufull && -e "$ufull/.git") {
          $ctx->add("ug\0$up\0" . $hash_git_repo->($ufull, $depth + 1) . "\0");
        } elsif (-d $ufull) {
          $ctx->add("ud\0$up\0");
        } else {
          $ctx->add("uo\0$up\0");
        }
      }
      my ($rc_gs, $gs_out) = run_git_raw($dir, "ls-files", "--stage", "-z");
      exit 1 unless $rc_gs == 0;
      my %sub_nested;
      for my $ent (split(/\0/, $gs_out)) {
        if ($ent =~ /\A160000\s+([0-9a-f]+)\s+\d+\t(.+)\z/s) {
          $sub_nested{$2} = $1;
        }
      }
      for my $sp (sort keys %sub_nested) {
        my $sfull = "$dir/$sp";
        if (-d $sfull && -e "$sfull/.git") {
          $ctx->add("sub\0$sp\0$sub_nested{$sp}\0" . $hash_git_repo->($sfull, $depth + 1) . "\0");
        } else {
          $ctx->add("sub_absent\0$sp\0$sub_nested{$sp}\0");
        }
      }
      return $ctx->hexdigest;
    };

    open(my $uf, "<:raw", $untr_file) or exit 1;
    local $/ = "\0";
    my @paths;
    while (defined(my $p = <$uf>)) {
      chomp $p;
      next if $p eq "" || $p =~ /^\.cr-loop-handoff-round-[0-9]+\.md$/;
      push @paths, $p;
    }
    close $uf;
    @paths = sort @paths;

    open(my $sf, "<:raw", $stage_file) or exit 1;
    my %gitlinks;
    while (defined(my $ent = <$sf>)) {
      chomp $ent;
      if ($ent =~ /\A160000\s+([0-9a-f]+)\s+\d+\t(.+)\z/s) {
        $gitlinks{$2} = $1;
      }
    }
    close $sf;

    open(my $mf, ">:raw", $man_file) or exit 1;
    print $mf "tracked\t$dh\nindex\t$ih\nworktree\t$wh\n";
    for my $sp (sort keys %gitlinks) {
      my $full = "$root/$sp";
      my $ep = $sp; $ep =~ s/\\/\\\\/g; $ep =~ s/\n/\\n/g; $ep =~ s/\t/\\t/g;
      if (-d $full && -e "$full/.git") {
        my $sub_h = $hash_git_repo->($full, 1);
        print $mf "submodule\t$gitlinks{$sp}\t$sub_h\t$ep\n";
      } else {
        print $mf "submodule_uninit\t$gitlinks{$sp}\t$ep\n";
      }
    }
    for my $p (@paths) {
      my $full = "$root/$p";
      my $ep = $p; $ep =~ s/\\/\\\\/g; $ep =~ s/\n/\\n/g; $ep =~ s/\t/\\t/g;
      if (-l $full) {
        my $tgt = readlink($full); defined $tgt or exit 1;
        my $et = $tgt; $et =~ s/\\/\\\\/g; $et =~ s/\n/\\n/g; $et =~ s/\t/\\t/g;
        print $mf "link\t$ep\t$et\n";
      } elsif (-f $full) {
        open(my $hf, "-|", "git", "-C", $root, "hash-object", "--no-filters", "--", $full) or exit 1;
        my $oid = <$hf>; close $hf or exit 1;
        chomp $oid if defined $oid;
        (defined $oid && $oid =~ /^[0-9a-f]{40,64}$/) or exit 1;
        my $exec = (-x $full) ? "x" : "f";
        print $mf "file\t$exec\t$oid\t$ep\n";
      } elsif (-d $full) {
        if (-e "$full/.git") {
          my $sub_h = $hash_git_repo->($full, 1);
          print $mf "gitdir\t$sub_h\t$ep\n";
        } else {
          print $mf "dir\t$ep\n";
        }
      } else { print $mf "other\t$ep\n"; }
    }
    close $mf or exit 1;
  ' -- "$ROOT" "$dh" "$ih" "$wh" "$tuntr" "$tstage" "$tman" || { rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"; return 1; }
  vh=$(git -C "$ROOT" hash-object --stdin < "$tman" 2>/dev/null)
  rc=$?
  rm -f "$tdiff" "$tidx" "$twt" "$tuntr" "$tstage" "$tman"
  [ "$rc" -eq 0 ] && [ -n "$vh" ] || return 1
  printf 'v2:%s\n' "$vh"
}

compute_recurring() {
  perl -e '
    use strict; use warnings;
    my ($f) = @ARGV;
    open(my $fh, "<:encoding(UTF-8)", $f) or exit 0;
    my @lines = <$fh>; close $fh;
    my $start = 0;
    for (my $i = 0; $i < @lines; $i++) { $start = $i + 1 if $lines[$i] =~ /^## Converged\b/; }
    my ($in_round, %round_seen, %counts) = (0);
    for (my $i = $start; $i < @lines; $i++) {
      my $l = $lines[$i];
      if ($l =~ /^## Round /) { $in_round = 1; %round_seen = (); }
      elsif ($l =~ /^## /) { $in_round = 0; }
      elsif ($in_round && $l =~ /^### (C\d+)\b/) { $counts{$1}++ unless $round_seen{$1}++; }
    }
    my @rec = sort { my ($a1)=($a=~/(\d+)/); my ($b1)=($b=~/(\d+)/); $a1 <=> $b1 }
      grep { $counts{$_} >= 2 } keys %counts;
    print join(",", @rec);
  ' -- "$1"
}

compute_reopen_breached() {
  _crb_ledger="$1"; _crb_thresh="${2:-2}"; _crb_skip_p3="${3:-${SKIP_P3:-1}}"
  [ "$_crb_thresh" -gt 0 ] 2>/dev/null || return 0
  perl -e '
    use strict; use warnings;
    my ($f, $thresh, $skip_p3) = @ARGV;
    open(my $fh, "<:encoding(UTF-8)", $f) or exit 0;
    my @lines = <$fh>; close $fh;
    my $start = 0;
    for (my $i = 0; $i < @lines; $i++) { $start = $i + 1 if $lines[$i] =~ /^## Converged\b/; }
    my ($in_round, %round_seen, %reopens) = (0);
    for (my $i = $start; $i < @lines; $i++) {
      my $l = $lines[$i];
      if ($l =~ /^## Round \d+ (?:\x{2014}|--?) step-back\b/) {
        # Step-back resets the per-class reopen window and does not count its own pre-fix listing.
        %reopens = (); %round_seen = (); $in_round = 0;
      } elsif ($l =~ /^## Round \d+ (?:\x{2014}|--?) [a-z-]+ \(([^)]+)\)/) {
        $in_round = ($1 eq "post-rebase-confirmation") ? 0 : 1;
        %round_seen = ();
      } elsif ($l =~ /^## Round /) {
        $in_round = 1; %round_seen = ();
      } elsif ($l =~ /^## /) {
        $in_round = 0;
      } elsif ($in_round && $l =~ /^### (C\d+)\s+\(reopened\)\s+\[(P[0-3])\]/) {
        next if $skip_p3 eq "1" && $2 eq "P3";
        $reopens{$1}++ unless $round_seen{$1}++;
      } elsif ($l =~ /^- note .*?: (?:accepted-risk|scope-excluded) \([^)]*\): (C\d+(?:,C\d+)*)/) {
        for my $ac (split /,/, $1) { delete $reopens{$ac}; }
      }
    }
    my @hit = map { "$_($reopens{$_})" }
      sort { my ($a1)=($a=~/(\d+)/); my ($b1)=($b=~/(\d+)/); $a1 <=> $b1 }
      grep { $reopens{$_} >= $thresh } keys %reopens;
    print join(",", @hit);
  ' -- "$_crb_ledger" "$_crb_thresh" "$_crb_skip_p3"
}

validate_risk_pending_state() {
  _vr_head="$1"; _vr_base_sha="${2:-}"
  RISK_VALID_ERR=""
  if [ -n "$ROUND_BLOCKER" ]; then
    RISK_VALID_ERR="$ROUND_BLOCKER"
    return 1
  fi
  _vr_fp=$(sget risk_pending_fp); _vr_rnd=$(sget risk_pending_round); _vr_cls=$(sget risk_pending_classes)
  if [ -z "$_vr_fp" ] || [ -z "$_vr_rnd" ] || [ -z "$_vr_cls" ]; then
    RISK_VALID_ERR="no P0/P1-free risk-acceptable findings awaiting confirmation"
    return 1
  fi
  _vr_lfr=$(snum latest_finished_round)
  if [ "$_vr_rnd" != "$_vr_lfr" ]; then
    RISK_VALID_ERR="pending risk confirmation (round $_vr_rnd) superseded by round $_vr_lfr"
    return 1
  fi
  _vr_rhead=$(sget risk_pending_head); _vr_rbase=$(sget risk_pending_base_sha)
  _vr_rp3=$(sget risk_pending_skip_p3); _vr_rtf=$(sget risk_pending_tree_fp); _vr_rhm=$(sget risk_pending_head_moves)
  if [ "$_vr_head" != "$_vr_rhead" ]; then
    RISK_VALID_ERR="HEAD mismatch (expected $_vr_rhead, got $_vr_head)"
    return 1
  fi
  if ! policy_matches "$_vr_rp3"; then
    RISK_VALID_ERR="$POLICY_ERR"
    return 1
  fi
  if [ -n "$_vr_base_sha" ] && [ "$_vr_base_sha" != "$_vr_rbase" ]; then
    RISK_VALID_ERR="base mismatch (expected $_vr_rbase, got $_vr_base_sha)"
    return 1
  fi
  if [ -n "$_vr_rhm" ]; then
    _vr_chm=$(head_moves) || { RISK_VALID_ERR="cannot read HEAD reflog"; return 1; }
    if [ "$_vr_chm" != "$_vr_rhm" ]; then
      RISK_VALID_ERR="HEAD moved and returned since round $_vr_rnd"
      return 1
    fi
  fi
  if [ -n "$_vr_rtf" ]; then
    _vr_ctf=$(tree_fp_v2) || { RISK_VALID_ERR="cannot snapshot working tree"; return 1; }
    if [ "$_vr_ctf" != "$_vr_rtf" ]; then
      RISK_VALID_ERR="working tree changed since round $_vr_rnd"
      return 1
    fi
  fi
  return 0
}

validate_p1_appeal_pending_state() {
  _vp_head="$1"; _vp_base_sha="${2:-}"
  P1_APPEAL_VALID_ERR=""
  if [ -n "$ROUND_BLOCKER" ]; then
    P1_APPEAL_VALID_ERR="$ROUND_BLOCKER"
    return 1
  fi
  _vp_fp=$(sget p1_appeal_pending_fp); _vp_rnd=$(sget p1_appeal_pending_round); _vp_cls=$(sget p1_appeal_pending_classes)
  if [ -z "$_vp_fp" ] || [ -z "$_vp_rnd" ] || [ -z "$_vp_cls" ]; then
    P1_APPEAL_VALID_ERR="no late-round P0-free P1 findings eligible for downgrade appeal"
    return 1
  fi
  _vp_ric=$(snum rounds_in_cycle)
  if [ "$_vp_ric" -lt 3 ]; then
    P1_APPEAL_VALID_ERR="P1 downgrade appeal requires rounds_in_cycle >= 3 (current $_vp_ric)"
    return 1
  fi
  _vp_lfr=$(snum latest_finished_round)
  if [ "$_vp_rnd" != "$_vp_lfr" ]; then
    P1_APPEAL_VALID_ERR="pending P1 appeal (round $_vp_rnd) superseded by round $_vp_lfr"
    return 1
  fi
  _vp_rhead=$(sget p1_appeal_pending_head); _vp_rbase=$(sget p1_appeal_pending_base_sha)
  _vp_rp3=$(sget p1_appeal_pending_skip_p3); _vp_rtf=$(sget p1_appeal_pending_tree_fp); _vp_rhm=$(sget p1_appeal_pending_head_moves)
  if [ "$_vp_head" != "$_vp_rhead" ]; then
    P1_APPEAL_VALID_ERR="HEAD mismatch (expected $_vp_rhead, got $_vp_head)"
    return 1
  fi
  if ! policy_matches "$_vp_rp3"; then
    P1_APPEAL_VALID_ERR="$POLICY_ERR"
    return 1
  fi
  if [ -n "$_vp_base_sha" ] && [ "$_vp_base_sha" != "$_vp_rbase" ]; then
    P1_APPEAL_VALID_ERR="base mismatch (expected $_vp_rbase, got $_vp_base_sha)"
    return 1
  fi
  if [ -n "$_vp_rhm" ]; then
    _vp_chm=$(head_moves) || { P1_APPEAL_VALID_ERR="cannot read HEAD reflog"; return 1; }
    if [ "$_vp_chm" != "$_vp_rhm" ]; then
      P1_APPEAL_VALID_ERR="HEAD moved and returned since round $_vp_rnd"
      return 1
    fi
  fi
  if [ -n "$_vp_rtf" ]; then
    _vp_ctf=$(tree_fp_v2) || { P1_APPEAL_VALID_ERR="cannot snapshot working tree"; return 1; }
    if [ "$_vp_ctf" != "$_vp_rtf" ]; then
      P1_APPEAL_VALID_ERR="working tree changed since round $_vp_rnd"
      return 1
    fi
  fi
  return 0
}

validate_dispute_pending_state() {
  _vd_head="$1"; _vd_base_sha="${2:-}"
  DISPUTE_VALID_ERR=""
  if [ -n "$ROUND_BLOCKER" ]; then
    DISPUTE_VALID_ERR="$ROUND_BLOCKER"
    return 1
  fi
  _vd_fp=$(sget dispute_pending_fp); _vd_rnd=$(sget dispute_pending_round); _vd_cls=$(sget dispute_pending_classes)
  if [ -z "$_vd_fp" ] || [ -z "$_vd_rnd" ] || [ -z "$_vd_cls" ]; then
    DISPUTE_VALID_ERR="no open blocking findings awaiting scope/severity adjudication"
    return 1
  fi
  _vd_lfr=$(snum latest_finished_round)
  if [ "$_vd_rnd" != "$_vd_lfr" ]; then
    DISPUTE_VALID_ERR="pending scope dispute (round $_vd_rnd) superseded by round $_vd_lfr"
    return 1
  fi
  _vd_rhead=$(sget dispute_pending_head); _vd_rbase=$(sget dispute_pending_base_sha)
  _vd_rp3=$(sget dispute_pending_skip_p3); _vd_rtf=$(sget dispute_pending_tree_fp); _vd_rhm=$(sget dispute_pending_head_moves)
  if [ "$_vd_head" != "$_vd_rhead" ]; then
    DISPUTE_VALID_ERR="HEAD mismatch (expected $_vd_rhead, got $_vd_head)"
    return 1
  fi
  if ! policy_matches "$_vd_rp3"; then
    DISPUTE_VALID_ERR="$POLICY_ERR"
    return 1
  fi
  if [ -n "$_vd_base_sha" ] && [ "$_vd_base_sha" != "$_vd_rbase" ]; then
    DISPUTE_VALID_ERR="base mismatch (expected $_vd_rbase, got $_vd_base_sha)"
    return 1
  fi
  if [ -n "$_vd_rhm" ]; then
    _vd_chm=$(head_moves) || { DISPUTE_VALID_ERR="cannot read HEAD reflog"; return 1; }
    if [ "$_vd_chm" != "$_vd_rhm" ]; then
      DISPUTE_VALID_ERR="HEAD moved and returned since round $_vd_rnd"
      return 1
    fi
  fi
  if [ -n "$_vd_rtf" ]; then
    _vd_ctf=$(tree_fp_v2) || { DISPUTE_VALID_ERR="cannot snapshot working tree"; return 1; }
    if [ "$_vd_ctf" != "$_vd_rtf" ]; then
      DISPUTE_VALID_ERR="working tree changed since round $_vd_rnd"
      return 1
    fi
  fi
  return 0
}

effective_persisted_streak() {
  eh="$1"; eb="$2"
  pcs=$(snum clean_streak)
  [ "$pcs" -gt 0 ] || { printf '0\n'; return; }
  [ "$(sget last_clean_head)" = "$eh" ] || { printf '0\n'; return; }
  policy_matches "$(sget last_clean_skip_p3)" || { printf '0\n'; return; }
  if [ -n "$eb" ]; then
    [ "$(sget last_clean_base_sha)" = "$eb" ] || { printf '0\n'; return; }
  fi
  printf '%s\n' "$pcs"
}

# Frozen on first init. Missing keys mean legacy strict policy. An elevated
# effective tier can never use routine evidence, including a recorded result.
routine_enabled() {
  [ "$CR_TIER" != high-risk ] && [ "$(sget routine_review)" = 1 ]
}

# Evidence records its policy: SKIP_P3, a prefix if the round ran in ui-light, whose
# rules about tests no other tier shares, and a prefix for a routine closure. Legacy
# readers compare the field literally to 0/1, so none of them accepts a prefix. A bare
# value fits every tier, also from an older engine that recorded no tier.
policy_value() {
  if [ "$1" = ui-light ]; then printf 'ui-light-v1:%s' "$SKIP_P3"; else printf '%s' "$SKIP_P3"; fi
}

# The only check whether recorded evidence counts now. A refusal sets POLICY_ERR.
policy_matches() {
  POLICY_ERR="CR_LOOP_SKIP_P3 mismatch"
  case "$1" in
    *ui-light-v1:*)
      if [ "$CR_TIER" != ui-light ]; then
        POLICY_ERR="evidence earned in tier ui-light does not count in tier $CR_TIER"
        return 1
      fi ;;
  esac
  case "$1" in
    "$SKIP_P3"|"ui-light-v1:$SKIP_P3") return 0 ;;
    "routine-v1:$SKIP_P3"|"routine-ui-light-v1:$SKIP_P3") routine_enabled ;;
    *) return 1 ;;
  esac
}

read_convergence() {
  bch=$(sget base_converged_head); bcb=$(sget base_converged_base_sha); bcp=$(sget base_converged_skip_p3)
  prh=$(sget post_rebase_confirmed_head); prb=$(sget post_rebase_confirmed_base_sha); prp=$(sget post_rebase_confirmed_skip_p3); prr=$(sget post_rebase_confirmed_round)
  if [ -z "$prp" ] && [ -n "$prh" ] && [ -n "$prr" ] && [ "$prr" = "$(snum latest_finished_round)" ] && [ "$(sget last_clean_head)" = "$prh" ] && [ "$(sget last_clean_base_sha)" = "$prb" ]; then
    prp=$(sget last_clean_skip_p3)
  fi
  CONV_ERR=""  # why a record does not count
  if ! policy_matches "$bcp"; then [ -z "$bch" ] || CONV_ERR="$POLICY_ERR"; bch=""; prh=""; fi
  if ! policy_matches "$prp"; then [ -z "$prh" ] || CONV_ERR="$POLICY_ERR"; prh=""; fi
  conv_head="$bch"; conv_base="$bcb"
  if [ -n "$prh" ]; then conv_head="$prh"; conv_base="$prb"; fi
  if [ -z "$conv_head" ]; then conv_base=""; fi
}

# The host attests to the impact and focused checks. The machine verifies
# council completeness, round order and ancestry. Never mint a second clean.
routine_candidates() {
  routine_basis=""; local_parent=""
  routine_enabled && policy_matches "$policy" || return 0
  [ -z "$slot_chk$partial_reason$dismissed_file" ] && [ "$rules_open" = 0 ] || return 0
  if [ "$n:$purpose:$mode" = "1:initial-full:full" ] && [ "$valid_cnt" -ge 2 ]; then
    case "$verdict" in
      clean|p3-only) routine_basis=initial-full ;;
      dirty) if [ "$c0" = 0 ] && [ "$c1" = 0 ]; then local_parent="$reviewed"; fi ;;
    esac
  elif [ "$n:$purpose:$mode" = "2:incremental:incremental" ] &&
       [ -n "$local_impact" ] && [ "$diff_bloat_warning" = 0 ] &&
       [ -n "$(sget routine_local_parent)" ] &&
       [ "$(mget "$d" since)" = "$(sget routine_local_parent)" ] &&
       [ "$(git show -s --format=%P "$reviewed")" = "$(sget routine_local_parent)" ] &&
       [ "$(sget last_reviewed_base_sha)" = "$rbase" ] &&
       [ "$(sget last_reviewed_skip_p3)" = "$policy" ] &&
       [ "$(snum clean_streak)" = 0 ] && [ -z "$(sget risk_confirm_head)" ]; then
    case "$verdict" in clean|p3-only) routine_basis=local-impact ;; esac
  fi
}

routine_ready() {
  [ "$1" = 1 ] && [ -n "$2" ] && [ -z "$ACTIVE_ROUND" ] && routine_enabled || return 1
  case "$(sget routine_basis):$(snum latest_finished_round):$(snum rounds_started)" in
    initial-full:1:1|local-impact:2:2) return 0 ;;
    *) return 1 ;;
  esac
}

# ----------------------------------------------------------- subcommands ----

cmd_init() {
  resolve_paths
  recover_staged_reset
  routine=0
  ign_set=""; tier_set=""; sb_text=""; sb_file=""; sb_text_set=0; sb_file_set=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --routine) routine=1; shift ;;
      --tier)
        [ $# -ge 2 ] || die "init: --tier requires high-risk|standard|ui-light"
        case "$2" in high-risk|standard|ui-light) tier_set="$2" ;; *) die "init: --tier must be high-risk, standard, or ui-light (got '$2')" ;; esac
        shift 2 ;;
      --scope-brief) [ $# -ge 2 ] || die "init: --scope-brief requires text"; sb_text="$2"; sb_text_set=1; shift 2 ;;
      --scope-brief-file) [ $# -ge 2 ] || die "init: --scope-brief-file requires a path"; sb_file="$2"; sb_file_set=1; shift 2 ;;
      --ignore-project-config) ign_set=1; shift ;;
      --use-project-config) ign_set=0; shift ;;
      *) die "init: unknown arg $1" ;;
    esac
  done
  if [ "$routine" = 1 ]; then
    case "$tier_set" in standard|ui-light) ;; *) die "init: --routine requires --tier standard or ui-light" ;; esac
    [ "${CR_LOOP_TIER:-}" != high-risk ] || die "init: high-risk cannot opt into --routine"
    if [ -f "$STATE" ] && [ "$(sget routine_review)" != 1 ] && [ "$(sget reset_pending_init)" != 1 ]; then
      die "init: cannot weaken an existing review with --routine"
    fi
  fi
  ensure_state
  if [ -n "$tier_set" ] && [ "$tier_set" != high-risk ] && [ "$(sget routine_escalated)" = 1 ]; then
    die "init: cannot downgrade an escalated review"
  fi
  if [ "$sb_text_set" -eq 1 ] && [ "$sb_file_set" -eq 1 ]; then
    die "init: pass either --scope-brief or --scope-brief-file, not both"
  fi
  if [ "$sb_text_set" -eq 1 ]; then
    save_scope_brief text "$sb_text"
  elif [ "$sb_file_set" -eq 1 ]; then
    save_scope_brief file "$sb_file"
  fi
  _init_clear_rpi=0; [ "$(sget reset_pending_init)" = "1" ] && _init_clear_rpi=1
  if [ -n "$ign_set" ] || [ -n "$tier_set" ] || [ "$_init_clear_rpi" -eq 1 ]; then
    [ ! -L "$STATE" ] && [ ! -d "$STATE" ] || die "init: invalid state target $STATE"
    stmp="$STATE.tmp.$$"
    set --
    if [ -n "$ign_set" ]; then set -- "$@" "ignore_project_config=$ign_set"; fi
    if [ -n "$tier_set" ]; then
      set -- "$@" "cr_loop_tier=$tier_set"
      # tier_floor records an upgrade from ui-light, which the original stage environment
      # must not undo: ui-light was in force until now, or a round has used it. A later
      # explicit choice moves the floor or removes it.
      resolve_knobs "$ign_set"
      if [ "$tier_set" = ui-light ]; then
        set -- "$@" "tier_floor="
      elif [ "$CR_TIER" = ui-light ] || [ "$(sget ui_light_round)" = 1 ] || [ -n "$(sget tier_floor)" ]; then
        set -- "$@" "tier_floor=$tier_set"
      fi
    fi
    if [ "$tier_set" = high-risk ] && [ "$(sget routine_review)" = 1 ]; then
      set -- "$@" "routine_review=0" "routine_escalated=1"
    elif [ "$routine" = 1 ]; then
      set -- "$@" "routine_review=1"
    fi
    if [ "$_init_clear_rpi" -eq 1 ]; then set -- "$@" "reset_pending_init="; fi
    build_state_file "$stmp" "$@"
    mv "$stmp" "$STATE" || { rm -f "$stmp"; die "init: failed saving branch settings"; }
  fi
  resolve_knobs "$ign_set"
  read_convergence
  branch_cycle_counts
  cs=$(snum clean_streak); policy_matches "$(sget last_clean_skip_p3)" || cs=0
  printf 'ROUTINE_REVIEW=%s\n' "$(snum routine_review)"
  ucfg=$(user_config_path)
  sb_set=0; [ -f "$STATE_DIR/scope-brief.md" ] && [ ! -L "$STATE_DIR/scope-brief.md" ] && [ -s "$STATE_DIR/scope-brief.md" ] && sb_set=1
  printf 'T3_CR_VERSION=%s\nBRANCH=%s\nSTATE_DIR=%s\nLEDGER=%s\n' "$SELF_VERSION" "$BRANCH" "$STATE_DIR" "$LEDGER"
  printf 'USER_CONFIG=%s\nCONFIGURED=%s\nPROJECT_CONFIG_IGNORED=%s\nSCOPE_BRIEF_SET=%s\n' "$ucfg" "$([ -f "$ucfg" ] && echo 1 || echo 0)" "$PROJECT_CONFIG_IGNORED_ACTIVE" "$sb_set"
  printf 'CR_LOOP_TIER=%s\nRISK_PROMPT_ROUND=%s\nROUND_CAP=%s\nMAX_STEP_BACKS=%s\nMAX_ROUNDS=%s\nMAX_CLASS_REOPENS=%s\nMAX_CYCLES=%s\nSKIP_P3=%s\nREQUIRE_REBASED=%s\nPR_AUTO_REBASE=%s\n' \
    "$CR_TIER" "$RISK_PROMPT_ROUND" "$ROUND_CAP" "$MAX_STEP_BACKS" "$MAX_ROUNDS" "$MAX_CLASS_REOPENS" "$MAX_CYCLES" "$SKIP_P3" "$REQUIRE_REBASED" "$PR_AUTO_REBASE"
  printf 'ROUNDS_TOTAL=%s\nROUNDS_IN_CYCLE=%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\nCYCLES_IN_BRANCH=%s/%s\nDIRTY_SINCE_STEP_BACK=%s\nSTEP_BACKS_DONE=%s\n' \
    "$(snum rounds_total)" "$(snum rounds_in_cycle)" "$C_STARTED" "$C_COMPLETED" "$CYCLES_USED" "$MAX_CYCLES" "$(snum dirty_since_step_back)" "$(snum step_backs_done)"
  printf 'CLEAN_STREAK=%s\nLAST_CLEAN_HEAD=%s\nLAST_CLEAN_MODE=%s\nLAST_REVIEWED_HEAD=%s\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\nCLASSES=%s\n' \
    "$cs" "$(sget last_clean_head)" "$(sget last_clean_mode)" "$(sget last_reviewed_head)" "$conv_head" "$conv_base" "$(( $(snum next_class_id) - 1 ))"
  ar="$ACTIVE_ROUND"
  if [ -n "$ar" ] && [ -d "$ar" ]; then printf 'ACTIVE_ROUND=%s\n' "$ar"; fi
  return 0
}

cmd_set_scope_brief() {
  resolve_paths; ensure_state
  sb_text=""; sb_file=""; sb_text_set=0; sb_file_set=0; sb_clear=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --text) [ $# -ge 2 ] || die "set-scope-brief: --text requires text"; sb_text="$2"; sb_text_set=1; shift 2 ;;
      --file) [ $# -ge 2 ] || die "set-scope-brief: --file requires a path"; sb_file="$2"; sb_file_set=1; shift 2 ;;
      --clear) sb_clear=1; shift ;;
      *) die "set-scope-brief: unknown arg $1" ;;
    esac
  done
  modes=$(( sb_text_set + sb_file_set + sb_clear ))
  [ "$modes" -eq 1 ] || die "set-scope-brief: pass exactly one of --text, --file, or --clear"
  if [ "$sb_clear" -eq 1 ]; then
    save_scope_brief clear
    printf 'SCOPE_BRIEF_SET=0\nSCOPE_BRIEF_PATH=%s/scope-brief.md\n' "$STATE_DIR"
  elif [ "$sb_text_set" -eq 1 ]; then
    save_scope_brief text "$sb_text"
    printf 'SCOPE_BRIEF_SET=1\nSCOPE_BRIEF_PATH=%s/scope-brief.md\n' "$STATE_DIR"
  else
    save_scope_brief file "$sb_file"
    printf 'SCOPE_BRIEF_SET=1\nSCOPE_BRIEF_PATH=%s/scope-brief.md\n' "$STATE_DIR"
  fi
}

cmd_next() {
  resolve_paths; ensure_state
  base_arg=""; purpose_arg=""; cs_explicit=0; cs=0; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --base) [ $# -ge 2 ] || die "next: --base requires a value"; base_arg="$2"; shift 2 ;;
      --purpose) [ $# -ge 2 ] || die "next: --purpose requires a value"; purpose_arg="$2"; shift 2 ;;
      --clean-streak) [ $# -ge 2 ] || die "next: --clean-streak requires a value"; cs_explicit=1; cs="$2"; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "next: unknown arg $1" ;;
    esac
  done
  resolve_knobs "$ign_arg"
  is_uint "$cs" || die "--clean-streak must be an integer"
  head=$(git rev-parse HEAD) || die "next: cannot resolve HEAD"
  base_sha=""
  if [ -n "$base_arg" ]; then
    base_sha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "next: --base '$base_arg' does not resolve"
  fi

  # Priority 1: pending active_round exists
  ar="$ACTIVE_ROUND"
  if [ -n "$ar" ]; then
    printf 'PURPOSE=resume\nROUND_DIR=%s\nREASON=active round in progress — resume or cancel before starting another\n' "$ar"
    return 0
  fi

  # Priority 2: explicit post-rebase confirmation
  if [ "$purpose_arg" = "post-rebase-confirmation" ]; then
    printf 'PURPOSE=post-rebase-confirmation\nMODE=full\nPROFILE=default\n'
    if [ "$cs_explicit" -eq 0 ]; then
      _p2_cs=$(effective_persisted_streak "$head" "$base_sha")
      eval_cycle_budget "$head" "$base_sha" "$_p2_cs" "post-rebase-confirmation"
      if emit_pending_mandatory_4r "$head" "$base_sha"; then
        if [ "$MAX_CYCLES" -gt 0 ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ] && [ "$(sget risk_pending_purpose)" = "post-rebase-confirmation" ]; then
          printf 'STOP_REQUIRED=1\nSTOP_REASON=max-cycles-reached\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
            "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
        fi
      fi
    fi
    printf 'REASON=single full confirmation round after PR 8.0 rebase\n'
    return 0
  fi

  if [ "$cs_explicit" -eq 0 ]; then
    cs=$(effective_persisted_streak "$head" "$base_sha")
  fi
  dsb=$(snum dirty_since_step_back); sbd=$(snum step_backs_done)
  ric=$(snum rounds_in_cycle)
  last=$(sget last_reviewed_head); lrb=$(sget last_reviewed_base_sha)
  lcm=$(sget last_clean_mode)
  eval_cycle_budget "$head" "$base_sha" "$cs" ""

  # Priority 3a: already recorded convergence on this exact HEAD/base/policy
  if [ "$cs_explicit" -eq 0 ]; then
    if [ -n "$bch" ] && [ "$bch" = "$head" ] && { [ -z "$base_sha" ] || [ "$bcb" = "$base_sha" ]; }; then
      printf 'PURPOSE=converged\nMODE=converged\nCONVERGENCE_RECORDED=1\nCLEAN_STREAK=%s\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\nREASON=recorded convergence already holds for this HEAD/base/policy\n' \
        "$cs" "$bch" "$bcb"
      return 0
    fi
    if [ -n "$bch" ] && [ -n "$prh" ] && [ "$prh" = "$head" ] && { [ -z "$base_sha" ] || [ "$prb" = "$base_sha" ]; }; then
      printf 'PURPOSE=converged\nMODE=converged\nCONVERGENCE_RECORDED=1\nPOST_REBASE_CONFIRMED=1\n'
      [ "$prr" = "fast-pass" ] && printf 'POST_REBASE_FAST_PASS=1\n'
      printf 'CLEAN_STREAK=%s\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\nREASON=recorded post-rebase confirmation already holds for this HEAD/base/policy\n' \
        "$cs" "$prh" "$prb"
      return 0
    fi
    # Priority 3a2: unrecorded post-rebase confirmation ready -> direct mark-converged --post-rebase
    if [ "$CB_POST_REBASE_READY" -eq 1 ]; then
      printf 'PURPOSE=converged\nMODE=converged\nCONVERGENCE_RECORDED=0\nPOST_REBASE_READY=1\nCLEAN_STREAK=%s\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\nREASON=post-rebase confirmation passed on this HEAD/base/policy — run mark-converged --post-rebase before step 8\n' \
        "$cs" "$head" "$(sget last_clean_base_sha)"
      return 0
    fi
  fi

  # Priority 3b: pending 4h rule-file human approval on this exact HEAD/base/policy
  rp_v=$(sget rules_pending_verdict); rp_r=$(sget rules_pending_round)
  rp_h=$(sget rules_pending_head); rp_b=$(sget rules_pending_base_sha); rp_p=$(sget rules_pending_skip_p3)
  rp_purp=$(sget rules_pending_purpose)
  if [ "$cs_explicit" -eq 0 ] && { [ "$CB_OVER_BUDGET" -eq 0 ] || [ "$CB_POST_REBASE_RETRY" -eq 1 ]; } && { [ "$rp_purp" = "post-rebase-confirmation" ] || [ "$CB_CAP_NEW_BLOCKED" -eq 0 ]; } && \
     [ "$rp_v" = "needs-human" ] && [ -n "$rp_r" ] && [ "$rp_r" = "$(snum latest_finished_round)" ] && [ "$rp_h" = "$head" ] && policy_matches "$rp_p" && { [ -z "$base_sha" ] || [ "$rp_b" = "$base_sha" ]; }; then
    printf 'PURPOSE=needs-human\nMODE=needs-human\nRULES_FP=%s\nREASON=rule-file edits awaiting human ack-rules before continuing\n' "$(sget rules_pending_fp)"
    return 0
  fi

  # Priority 3b2: only the post-rebase confirmation does not count now -> repeat it, not the cycle
  if [ "$CB_POST_REBASE_RETRY" -eq 1 ]; then
    printf 'PURPOSE=post-rebase-confirmation\nMODE=full\nPROFILE=default\nREASON=the convergence before the rebase still counts, its confirmation does not: %s\n' \
      "$CB_RETRY_REASON"
    return 0
  fi

  # Priority 3c2: branch-level cross-cycle hard cap -> stop (forbid starting or continuing an over-budget ordinary cycle)
  if [ "$CB_BLOCKS_ORDINARY" -eq 1 ]; then
    printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=max-cycles-reached\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
      "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
    if [ "$cs_explicit" -eq 0 ] && { [ "$CB_OVER_BUDGET" -eq 0 ] || { [ "$(sget risk_pending_purpose)" = "post-rebase-confirmation" ] && [ -n "$(sget risk_pending_prev_bch)" ]; }; }; then
      emit_pending_mandatory_4r "$head" "$base_sha"
    fi
    printf 'REASON=branch reached hard cross-cycle budget (%s/%s) — run diagnose --base for executable exits (no new cycle)\n' \
      "$CYCLES_USED" "$MAX_CYCLES"
    return 0
  fi

  # Priority 3a3: unrecorded ordinary convergence ready (within budget)
  if [ "$cs_explicit" -eq 0 ]; then
    if routine_ready "$cs" "$base_sha"; then
      printf 'PURPOSE=converged\nMODE=converged\nCONVERGENCE_RECORDED=0\nCLEAN_STREAK=1\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\nROUTINE_BASIS=%s\n' \
        "$head" "$base_sha" "$(sget routine_basis)"
      return 0
    fi
    if [ "$cs" -ge 2 ] && [ "$lcm" = "full" ]; then
      printf 'PURPOSE=converged\nMODE=converged\nCONVERGENCE_RECORDED=0\nCLEAN_STREAK=%s\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\nREASON=two clean rounds passed on this HEAD/base/policy — run mark-converged before step 8\n' \
        "$cs" "$head" "$(sget last_clean_base_sha)"
      return 0
    fi
  fi

  # Priority 3c: 4r post-accept-risk confirmation round on this exact HEAD/base/policy (must not be preempted by ROUND_CAP)
  rc_h=$(sget risk_confirm_head); rc_b=$(sget risk_confirm_base_sha); rc_p=$(sget risk_confirm_skip_p3)
  if [ "$cs_explicit" -eq 0 ] && [ "$cs" -ge 1 ] && [ -n "$rc_h" ] && [ "$rc_h" = "$head" ] && policy_matches "$rc_p" && { [ -z "$base_sha" ] || [ "$rc_b" = "$base_sha" ]; }; then
    printf 'PURPOSE=confirmation-full\nMODE=full\nPROFILE=default\nREASON=4r post-accept-risk confirmation round on the same HEAD (whole diff + ledger)\n'
    return 0
  fi

  # Priority 3d: hard total-round budget per cycle -> stop (allow a single confirmation-full if cs >= 1)
  if [ "$MAX_ROUNDS" -gt 0 ] && [ "$cs" -eq 0 ] && [ "$ric" -ge "$MAX_ROUNDS" ]; then
    if [ "$MAX_CYCLES" -gt 0 ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ]; then
      printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=max-cycles-reached\nUNDERLYING_STOP_REASON=max-rounds-reached\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\nROUNDS_IN_CYCLE=%s/%s\n' \
        "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED" "$ric" "$MAX_ROUNDS"
      [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
      printf 'REASON=final allowed cycle (%s/%s) reached hard round budget (%s/%s) — run diagnose --base for executable exits (no new cycle)\n' \
        "$CYCLES_USED" "$MAX_CYCLES" "$ric" "$MAX_ROUNDS"
    else
      printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=max-rounds-reached\nCYCLES_IN_BRANCH=%s/%s\nROUNDS_IN_CYCLE=%s/%s\n' \
        "$CYCLES_USED" "$MAX_CYCLES" "$ric" "$MAX_ROUNDS"
      [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
      printf 'REASON=cycle reached hard round budget (%s/%s) — run diagnose and choose a root-cause exit (no inertial +1)\n' \
        "$ric" "$MAX_ROUNDS"
    fi
    return 0
  fi

  # Priority 4: round cap OR per-class reopen breaker -> step-back (council) or stop
  rb=""
  if [ "$ROUND_CAP" -gt 0 ] && [ "$MAX_CLASS_REOPENS" -gt 0 ] && [ "$cs" -eq 0 ]; then
    rb=$(compute_reopen_breached "$LEDGER" "$MAX_CLASS_REOPENS" "$SKIP_P3")
  fi
  if [ "$ROUND_CAP" -gt 0 ] && { [ "$dsb" -ge "$ROUND_CAP" ] || [ -n "$rb" ]; }; then
    if [ "$sbd" -lt "$MAX_STEP_BACKS" ]; then
      if [ "$MAX_ROUNDS" -gt 0 ] && [ "$(( ric + 1 ))" -ge "$MAX_ROUNDS" ]; then
        if [ "$MAX_CYCLES" -gt 0 ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ]; then
          printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=max-cycles-reached\nUNDERLYING_STOP_REASON=max-rounds-reached\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\nROUNDS_IN_CYCLE=%s/%s\n' \
            "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED" "$ric" "$MAX_ROUNDS"
        else
          printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=max-rounds-reached\nCYCLES_IN_BRANCH=%s/%s\nROUNDS_IN_CYCLE=%s/%s\n' \
            "$CYCLES_USED" "$MAX_CYCLES" "$ric" "$MAX_ROUNDS"
        fi
        [ -n "$rb" ] && printf 'REOPEN_BREACHED=%s\n' "$rb"
        [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
        printf 'REASON=only 1 round left in cycle budget (%s/%s) — insufficient for step-back plus verification; run diagnose --base for executable exits\n' "$ric" "$MAX_ROUNDS"
      elif [ -n "$rb" ] && [ "$dsb" -lt "$ROUND_CAP" ]; then
        printf 'PURPOSE=step-back\nMODE=step-back\nPROFILE=council\nREOPEN_BREACHED=%s\n' "$rb"
        [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
        printf 'REASON=per-class reopen breaker triggered (%s >= %s reopens since last step-back)\n' "$rb" "$MAX_CLASS_REOPENS"
      else
        printf 'PURPOSE=step-back\nMODE=step-back\nPROFILE=council\n'
        [ -n "$rb" ] && printf 'REOPEN_BREACHED=%s\n' "$rb"
        [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
        printf 'REASON=%s dirty rounds since last step-back (cap %s)\n' "$dsb" "$ROUND_CAP"
      fi
    else
      _p4_reason="step-back-exhausted"
      if [ -n "$rb" ] && [ "$dsb" -lt "$ROUND_CAP" ]; then
        _p4_reason="class-reopen-exhausted"
      fi
      if [ "$MAX_CYCLES" -gt 0 ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ]; then
        printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=max-cycles-reached\nUNDERLYING_STOP_REASON=%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
          "$_p4_reason" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
        [ -n "$rb" ] && printf 'REOPEN_BREACHED=%s\n' "$rb"
        [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
        printf 'REASON=final allowed cycle (%s/%s) exhausted (%s; %s/%s step-backs used) — run diagnose --base for executable exits (no new cycle)\n' \
          "$CYCLES_USED" "$MAX_CYCLES" "$_p4_reason" "$sbd" "$MAX_STEP_BACKS"
      elif [ "$_p4_reason" = "class-reopen-exhausted" ]; then
        printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=class-reopen-exhausted\nCYCLES_IN_BRANCH=%s/%s\nREOPEN_BREACHED=%s\n' \
          "$CYCLES_USED" "$MAX_CYCLES" "$rb"
        [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
        printf 'REASON=class-reopen-exhausted (%s >= %s reopens; %s/%s step-backs used)\n' "$rb" "$MAX_CLASS_REOPENS" "$sbd" "$MAX_STEP_BACKS"
      else
        printf 'PURPOSE=stop\nMODE=stop\nSTOP_REQUIRED=1\nSTOP_REASON=step-back-exhausted\nCYCLES_IN_BRANCH=%s/%s\n' \
          "$CYCLES_USED" "$MAX_CYCLES"
        [ -n "$rb" ] && printf 'REOPEN_BREACHED=%s\n' "$rb"
        [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
        printf 'REASON=step-back-exhausted (%s/%s step-backs used, %s dirty rounds since)\n' "$sbd" "$MAX_STEP_BACKS" "$dsb"
      fi
    fi
    return 0
  fi

  # Priority 5: 2nd-round confirmation on same HEAD (default single model)
  if [ "$cs" -ge 1 ]; then
    printf 'PURPOSE=confirmation-full\nMODE=full\nPROFILE=default\nREASON=confirmation round on the same HEAD (whole diff + ledger)\n'
    return 0
  fi

  # Priority 6: new convergence cycle, material base switch, or last_reviewed_head lost ancestry -> initial-full (council)
  if [ "$CB_CYCLE_OPEN" -eq 0 ] || [ "$ric" -eq 0 ] || [ -z "$last" ] || { [ -n "$base_sha" ] && [ -n "$lrb" ] && [ "$lrb" != "$base_sha" ]; } || ! git merge-base --is-ancestor "$last" "$head" 2>/dev/null; then
    printf 'PURPOSE=initial-full\nMODE=full\nPROFILE=council\n'
    [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
    printf 'REASON=new convergence cycle, base switch, or rewritten history\n'
    return 0
  fi

  # Priority 7: same HEAD after a dirty/unacked round with no new commit
  if [ "$last" = "$head" ]; then
    printf 'PURPOSE=full\nMODE=full\nPROFILE=default\n'
    [ "$cs_explicit" -eq 0 ] && emit_pending_mandatory_4r "$head" "$base_sha"
    printf 'REASON=HEAD unchanged since last dirty/unacked round\n'
    return 0
  fi

  # Priority 8: last_reviewed_head is strict ancestor of HEAD -> incremental (default single model)
  printf 'PURPOSE=incremental\nMODE=incremental\nPROFILE=default\nSINCE=%s\nREASON=changes since last reviewed head\n' "$last"
}

write_prompt() {
  d="$1"; purpose="$2"; mode="$3"; base_ref="$4"; base_sha="$5"; head="$6"; since="$7"; n="$8"; rb_prompt="${9:-}"
  dsb=$(snum dirty_since_step_back); sbd=$(snum step_backs_done)
  p="$d/prompt.md"
  {
    printf 'You are an independent read-only code reviewer in an automated T3 Code review loop (t3-cr-loop %s).\n' "$SELF_VERSION"
    printf 'Repository root: %s\nBranch: %s\nReview base: %s (%s)\nReviewed HEAD: %s\nRound: %s   Purpose: %s   Mode: %s\n' \
      "$ROOT" "$BRANCH" "$base_ref" "$base_sha" "$head" "$n" "$purpose" "$mode"
    # t3-cr-context.pl compares the header above byte for byte.
    printf 'Review tier: %s\n\n' "$CR_TIER"
    printf 'READ-ONLY CONTRACT\n'
    printf -- '- Do NOT modify, create, or delete any file in the repository or working tree.\n'
    printf -- '- Do NOT run git write commands (commit, rebase, checkout, reset, stash, etc.) and do NOT spawn subagents.\n\n'
    printf 'SCOPE\n'
    case "$mode" in
      incremental)
        printf -- '- Review ONLY the changes since the last reviewed head: `git diff %s..%s`.\n' "$since" "$head"
        printf -- '  Read surrounding code for context only; do not rescan the rest of the branch.\n'
        printf -- '- Report (a) defects introduced here and (b) ledger classes whose fix is incomplete or regressed, citing all remaining instances.\n'
        ;;
      step-back)
        printf -- '- This branch has had %s dirty rounds since the last step-back (%s step-back(s) so far). Point fixes are not converging.\n' "$dsb" "$sbd"
        if [ -n "$rb_prompt" ]; then
          printf -- '- PER-CLASS REOPEN BREAKER TRIGGERED: %s (reopened >= %s times since last step-back).\n' "$rb_prompt" "$MAX_CLASS_REOPENS"
          printf -- '- For each breached class, FORBID per-callsite guard patches. Prefer the smallest in-scope shared fix and behavior regression. Use a source guard only if the architectural constraint cannot be tested otherwise.\n'
        fi
        printf -- '- Review the whole branch diff `git diff %s...%s` together with the FULL ledger.\n' "$base_sha" "$head"
        printf -- '- Main job: (1) identify RECURRING bug classes behind the ledger entries; (2) explain why the current approach structurally invites each;\n'
        printf -- '  (3) propose the structural approach change (single source of truth, ownership, invariant, API shape) plus prevention artifact in step_back[],\n'
        printf -- '  and list still-present instances in findings[].\n'
        ;;
      *)
        printf -- '- Review the whole branch diff `git diff %s...%s` (start with --stat, then inspect hunks and needed context).\n' "$base_sha" "$head"
        case "$purpose" in
          confirmation-full|post-rebase-confirmation)
            printf -- '- CONVERGENCE VERIFICATION ONLY: this branch already passed its prior review round on this code/cycle.\n'
            printf -- '- Verify: (1) zero P0/P1 defects; (2) zero regressions or cross-cutting issues introduced by earlier fixes/rebase; (3) zero incomplete or reopened ledger classes.\n'
            printf -- '- Do NOT hunt for brand-new low-ROI P2 nitpicks in already-reviewed unchanged hunks — record defensive/marginal polish as P3 or out_of_scope[] unless it causes a real user-visible bug or measurable regression.\n'
            ;;
          *)
            printf -- '- If the ledger already lists classes, also check for cross-cutting issues introduced together by earlier fixes.\n'
            printf -- '- Independently review the entire diff against the shared acceptance scope. Never divide responsibility by model or consult current peer reports. Report every supported P0/P1 even if others may find it. No finding quotas.\n'
            ;;
        esac
        ;;
    esac
    _wp_sb="$STATE_DIR/scope-brief.md"
    _wp_sw="$STATE_DIR/scope-whitelist.md"
    _wp_has_sb=0; [ -f "$_wp_sb" ] && [ ! -L "$_wp_sb" ] && [ -s "$_wp_sb" ] && _wp_has_sb=1
    _wp_has_sw=0; [ -f "$_wp_sw" ] && [ ! -L "$_wp_sw" ] && [ -s "$_wp_sw" ] && _wp_has_sw=1
    if [ "$_wp_has_sb" -eq 1 ] || [ "$_wp_has_sw" -eq 1 ]; then
      printf '\nREVIEW BOUNDARY & NON-GOALS (AUTHORITATIVE SCOPE)\n'
      printf -- '- Treat the scope, non-goals, and threat model below as authoritative for this branch.\n'
      printf -- '- Defensive hardening, speculative adversarial scenarios, or suggestions outside this boundary MUST go in out_of_scope[] and MUST NOT be filed as blocking findings (P0/P1/P2).\n'
      if [ "$_wp_has_sb" -eq 1 ]; then
        printf '\nBranch scope / non-goals / threat model:\n'
        cat "$_wp_sb"
      fi
      if [ "$_wp_has_sw" -eq 1 ]; then
        printf '\nUser-confirmed out-of-scope boundaries (do not re-report):\n'
        cat "$_wp_sw"
      fi
    fi
    bash "$RULES" prompt "$base_ref" "$base_sha" "$head" || return 1
    printf '\nLEDGER (no repeats)\n'
    printf -- '- Read the findings ledger first: %s\n' "$LEDGER"
    printf -- '- Never re-report a ledger class unless its fix is incomplete or regressed — then set reopens to its id (e.g. "C3") and fill still_wrong.\n'
    if [ "$CR_TIER" != ui-light ] && grep -q '^  Reclassified: P2 to P3 by ' "$LEDGER"; then
      printf -- '- Classes marked "Reclassified: P2 to P3" were lowered under tier ui-light, which no longer applies: judge them again under the tier of this round.\n'
    fi
    printf -- '- Never re-report classes noted as deferred / accepted / wontfix.\n'
    printf -- '- For classes noted as accepted-risk (known risk): skip ONLY within the exact user-confirmed instances, edge-case trigger/impact scope, AND any recorded `policy-boundary` — do NOT reopen an accepted class for another sub-rule combination that stays inside that accepted policy boundary without changing risk nature (e.g. still zero bad writes / same failure class); MUST still reopen with the original Cn id if new commits/rebases add new write/corruption paths, break the policy boundary, or escalate severity (e.g. to P0/P1).\n'
    printf -- '- For classes noted as scope-excluded (confirmed by user or recorded autonomous-mode ruling): do NOT re-report within the recorded out-of-scope boundary; place any related note in out_of_scope[] unless new code clearly violates an in-scope contract.\n'
    printf '\nWHAT TO REPORT\n'
    printf -- '- Only definite, actionable correctness, data-safety, concurrency or performance bugs introduced or left incomplete by this change.\n'
    printf -- '- Report confirmed medium/high defects outside this change (including other sites of the same cause) in out_of_scope[]. Include impact, priority, evidence and affected locations for the user to decide on a separate task. Never exclude a current regression.\n'
    printf -- '- Report bug CLASSES, not isolated lines: pattern, EVERY instance in scope, systematic fix, and prevention at source.\n'
    printf -- '- Proportionality & anti-over-engineering: requested fixes MUST be commensurate with real user/business impact under this repo'\''s actual threat model. Do NOT demand heavy custom parsers, multi-layer locking, or speculative adversarial hardening for low-probability or contrived scenarios. Suggestions whose fix complexity clearly outweighs real benefit belong in P3 or out_of_scope[], never P0/P1/P2.\n'
    printf -- '- Severity (classify strictly; if a finding fails ANY requirement of a level, downgrade it):\n'
    printf -- '  - P0: Data loss/corruption, wrong persistent write, security/privacy breach, or common-path crash/deadlock.\n'
    printf -- '  - P1: MUST satisfy BOTH (a) reproducible on a normal user/API path without narrow timing interleaving or contrived host setups, AND (b) causes material functional failure, broken contract, or wrong persistent state.\n'
    printf -- '  - P2: Real defects that fail P1'\''s bar — e.g. narrow/sub-frame concurrency races, fail-closed/zero-wrong-write edge cases recoverable by retry, platform/OS API limits, measurable perf regressions, or non-breaking UX/copy imprecision.\n'
    printf -- '  - P3: Minor defensive or cleanup items.\n'
    printf -- '- Every P1 or P2 MUST name a concrete defect in production code. '
    if [ "$CR_TIER" = ui-light ]; then
      printf 'This tier has no exception: a finding about tests alone is P3. Start its pattern with [test-only:<kind>], where <kind> is assertion, style, synthetic-edge, environment, mutation or obsolete-ui.\n'
    else
      printf 'The only exception, for P2: a real, unverified core business or data-safety behavior. Name that behavior and explain why the existing tests would miss its regression.\n'
    fi
    printf -- '- Without a production defect these are P3: assertion strictness, test style, missing synthetic edge tests, missing mutation proof, and assumptions about a narrow test environment.\n'
    printf -- '- Judge a test that damages real data or an external system by that damage in every tier, and name the affected data or system.\n'
    printf -- '- UI polish (styling, animation, color, copy, localized layout): do NOT request host-rendered pixel-sampling harnesses or mutation cycles. Report layout, pixel or snapshot tests that still expect a removed or redesigned UI as P3, unless they hide a production defect.\n'
    printf -- '- Pre-existing issues outside this change go in out_of_scope[] and do not count.\n'
    printf '\nSTRICT OUTPUT CONTRACT (CRITICAL — NO PROSE OUTSIDE JSON)\n'
    printf -- '- Return ONLY a single valid JSON object (bare or inside one ```json ... ``` fence) matching this exact schema — NO surrounding commentary, NO extra keys, NO duplicate keys:\n'
    printf '  {"summary":"<one concise paragraph>","verdict":"clean|findings","findings":[{"severity":"P0|P1|P2|P3","reopens":"|C3","title":"...","location":"file:line","pattern":"...","still_wrong":"","instances":["file:line"],"fix":"...","prevent":"..."}],"step_back":[],"out_of_scope":[{"location":"file:line","note":"..."}]}\n'
    printf -- '- verdict must be "clean" iff findings is empty, and "findings" iff findings is non-empty.\n'
    printf -- '- Write all JSON string values (summary, title, pattern, still_wrong, fix, prevent, step_back[], out_of_scope[]) strictly in English.\n'
    printf -- '- Keep summary and descriptions concise to avoid output truncation.\n'
    if [ "$mode" = "step-back" ]; then
      printf -- '- Populate step_back[] with {"classes":["C1"],"name":"...","invites_because":"...","approach_change":"...","prevent":"..."}.\n'
    else
      printf -- '- step_back must be [].\n'
    fi
  } > "$p"
}

cmd_prepare() {
  resolve_paths; ensure_state
  purpose=""; mode=""; base=""; since=""; slots=""; owner=""; ign_arg=""
  sb_text=""; sb_file=""; sb_text_set=0; sb_file_set=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --purpose) [ $# -ge 2 ] || die "prepare: --purpose requires a value"; purpose="$2"; shift 2 ;;
      --mode) [ $# -ge 2 ] || die "prepare: --mode requires a value"; mode="$2"; shift 2 ;;
      --base) [ $# -ge 2 ] || die "prepare: --base requires a value"; base="$2"; shift 2 ;;
      --since) [ $# -ge 2 ] || die "prepare: --since requires a value"; since="$2"; shift 2 ;;
      --slots) [ $# -ge 2 ] || die "prepare: --slots requires a value"; slots="$2"; shift 2 ;;
      --owner) [ $# -ge 2 ] || die "prepare: --owner requires a value"; owner="$2"; shift 2 ;;
      --scope-brief) [ $# -ge 2 ] || die "prepare: --scope-brief requires text"; sb_text="$2"; sb_text_set=1; shift 2 ;;
      --scope-brief-file) [ $# -ge 2 ] || die "prepare: --scope-brief-file requires a path"; sb_file="$2"; sb_file_set=1; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "prepare: unknown arg $1" ;;
    esac
  done
  if [ "$sb_text_set" -eq 1 ] && [ "$sb_file_set" -eq 1 ]; then
    die "prepare: pass either --scope-brief or --scope-brief-file, not both"
  fi
  if [ "$sb_text_set" -eq 1 ]; then
    save_scope_brief text "$sb_text"
  elif [ "$sb_file_set" -eq 1 ]; then
    save_scope_brief file "$sb_file"
  fi
  resolve_knobs "$ign_arg"
  case "$mode" in full|incremental|step-back) ;; *) die "prepare: --mode must be full|incremental|step-back" ;; esac
  [ -n "$purpose" ] || die "prepare: --purpose is required"
  [ -n "$base" ] || die "prepare: --base is required"
  [ -n "$slots" ] || die "prepare: --slots is required (comma-separated slot ids)"
  [ -n "$owner" ] || die "prepare: --owner <parent-thread-id> is required"

  ar="$ACTIVE_ROUND"
  if [ -n "$ar" ]; then
    die "prepare: an active round is already open: $ar (resume or cancel-round first)"
  fi

  base_sha=$(git rev-parse --verify --quiet "$base^{commit}") || die "prepare: --base '$base' does not resolve"
  head=$(git rev-parse HEAD) || die "prepare: cannot resolve HEAD"
  if [ "$purpose" = "post-rebase-confirmation" ]; then
    read_convergence
    case "$CR_TIER:$bcp" in
      ui-light:*) ;;
      *ui-light-v1:*) die "prepare: post-rebase-confirmation has no convergence to confirm ($CONV_ERR) — run next for fresh rounds" ;;
    esac
    if [ "$(sget rel_rebased_in_8_0)" = "1" ]; then
      _p_rel_tb=$(sget rel_target_base_sha)
      if [ -n "$_p_rel_tb" ] && [ "$base_sha" != "$_p_rel_tb" ]; then
        die "prepare: post-rebase-confirmation --base ($base_sha) does not match Step 8.0 target ($_p_rel_tb) — resolve release-state before running confirmation"
      fi
    fi
  else
    _prep_cs=$(effective_persisted_streak "$head" "$base_sha")
    eval_cycle_budget "$head" "$base_sha" "$_prep_cs" "$purpose"
    if [ "$CB_OVER_BUDGET" -eq 1 ] || [ "$CB_CAP_NEW_BLOCKED" -eq 1 ]; then
      [ "$CB_POST_REBASE_RETRY" -eq 0 ] || die "prepare: no new cycle is left ($CYCLES_USED/$MAX_CYCLES) — run the post-rebase-confirmation that next offers ($CB_RETRY_REASON)"
      die "prepare: branch reached hard cross-cycle budget ($CYCLES_USED/$MAX_CYCLES; STOP_REASON=max-cycles-reached) — run diagnose --base for executable exits"
    fi
  fi
  if [ "$mode" = "incremental" ]; then
    [ -n "$since" ] || die "prepare: incremental mode needs --since <sha>"
    since=$(git rev-parse --verify --quiet "$since^{commit}") || die "prepare: --since does not resolve"
    git merge-base --is-ancestor "$since" "$head" || die "prepare: --since is not ancestor of HEAD"
    [ "$since" != "$head" ] || die "prepare: HEAD unchanged since --since"
  fi
  hm=$(head_moves) || die "prepare: could not snapshot HEAD reflog (fail-closed)"
  tf=$(tree_fp_v2) || die "prepare: could not snapshot working tree (fail-closed)"

  trigger_rb=""
  if [ "$mode" = "step-back" ] && [ "$MAX_CLASS_REOPENS" -gt 0 ]; then
    trigger_rb=$(compute_reopen_breached "$LEDGER" "$MAX_CLASS_REOPENS" "$SKIP_P3")
  fi

  n=$(( $(snum rounds_started) + 1 ))
  d="$STATE_DIR/rounds/$(printf '%03d' "$n")-$purpose"
  mkdir -p "$STATE_DIR/rounds" && mkdir "$d" 2>/dev/null || die "prepare: round dir already exists: $d"
  {
    printf 'purpose=%s\nmode=%s\nbase_ref=%s\nbase_sha=%s\nsince=%s\nreviewed_head=%s\nround=%s\n' \
      "$purpose" "$mode" "$base" "$base_sha" "$since" "$head" "$n"
    printf 'owner_thread_id=%s\nroot=%s\nstarted_at=%s\nhead_moves=%s\ntree_fp=%s\ntrigger_reopen_breached=%s\n' \
      "$owner" "$ROOT" "$(now_utc)" "$hm" "$tf" "$trigger_rb"
    printf 'severity_policy=test-only-v1\ncr_tier=%s\nskip_p3=%s\nround_cap=%s\nmax_step_backs=%s\nmax_rounds=%s\nmax_class_reopens=%s\nmax_cycles=%s\nrisk_prompt_round=%s\n' \
      "$CR_TIER" "$SKIP_P3" "$ROUND_CAP" "$MAX_STEP_BACKS" "$MAX_ROUNDS" "$MAX_CLASS_REOPENS" "$MAX_CYCLES" "$RISK_PROMPT_ROUND"
  } > "$d/meta" || { rm -rf "$d"; die "prepare: cannot write meta"; }

  if ! write_prompt "$d" "$purpose" "$mode" "$base" "$base_sha" "$head" "$since" "$n" "$trigger_rb"; then
    rm -rf "$d"; die "prepare: failed building reviewer prompt (rule-file scan failed)"
  fi

  # Initialize active_round.json atomically.
  atmp="$d/active_round.json.tmp.$$"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($out, $n, $purpose, $mode, $base_ref, $base_sha, $head, $owner, $slots_csv, $now) = @ARGV;
    my %slot_map;
    my @order;
    for my $s (split(/,/, $slots_csv)) {
      $s =~ s/^\s+|\s+$//g;
      next unless length $s;
      die "invalid slot id '\''$s'\''\n" unless $s =~ /\A[A-Za-z0-9._-]+\z/ && $s ne "." && $s ne "..";
      die "duplicate slot id $s\n" if exists $slot_map{$s};
      push @order, $s;
      $slot_map{$s} = {
        slot => $s, attempt => 0, state => "unclaimed",
        providerInstanceId => "", model => "", optionsJson => "{}",
        clientRequestId => "", taskId => "", childThreadId => "", childRunId => "",
        resultFile => "", resultSha256 => "", rawInputSha256 => "", reason => "",
      };
    }
    die "no valid slots\n" unless @order;
    my $obj = {
      round => int($n), purpose => $purpose, mode => $mode,
      baseRef => $base_ref, baseSha => $base_sha, reviewedHead => $head,
      ownerThreadId => $owner, status => "active", createdAt => $now,
      slotOrder => \@order, slots => \%slot_map,
    };
    open(my $fh, ">:raw", $out) or die "cannot write $out\n";
    print $fh JSON::PP->new->utf8->pretty->canonical->encode($obj);
    close $fh or die "cannot close $out\n";
  ' -- "$atmp" "$n" "$purpose" "$mode" "$base" "$base_sha" "$head" "$owner" "$slots" "$(now_utc)" \
    || { rm -rf "$d"; die "prepare: cannot write active_round.json"; }
  mv "$atmp" "$d/active_round.json" || { rm -rf "$d"; die "prepare: cannot move active_round.json"; }

  stmp="$STATE.tmp.$$"
  set -- "rounds_started=$n" "active_round_dir=$d" "reset_pending_init="
  if [ -n "$ign_arg" ]; then set -- "$@" "ignore_project_config=$ign_arg"; fi
  if [ "$CR_TIER" = ui-light ]; then set -- "$@" "ui_light_round=1"; fi  # see tier_floor in cmd_init
  build_state_file "$stmp" "$@"
  mv "$stmp" "$STATE" || { rm -f "$stmp"; die "prepare: cannot update state"; }
  observe_cr prepare "$d"

  printf 'ROUND=%s\nPURPOSE=%s\nMODE=%s\nROUND_DIR=%s\nPROMPT=%s/prompt.md\nREVIEWED_HEAD=%s\nBASE_SHA=%s\n' \
    "$n" "$purpose" "$mode" "$d" "$d" "$head" "$base_sha"
}

# Atomic CAS slot transitions on active_round.json (all under branch flock).
cmd_claim_slot() {
  resolve_paths; ensure_state
  [ $# -ge 1 ] || die "claim-slot: ROUND_DIR required"
  d=$(validate_round_dir "$1"); shift
  slot=""; attempt=""; owner=""; prov=""; model=""; opts="{}"
  while [ $# -gt 0 ]; do
    case "$1" in
      --slot) [ $# -ge 2 ] || die "claim-slot: --slot requires a value"; slot="$2"; shift 2 ;;
      --attempt) [ $# -ge 2 ] || die "claim-slot: --attempt requires a value"; attempt="$2"; shift 2 ;;
      --owner) [ $# -ge 2 ] || die "claim-slot: --owner requires a value"; owner="$2"; shift 2 ;;
      --provider) [ $# -ge 2 ] || die "claim-slot: --provider requires a value"; prov="$2"; shift 2 ;;
      --model) [ $# -ge 2 ] || die "claim-slot: --model requires a value"; model="$2"; shift 2 ;;
      --options-json) [ $# -ge 2 ] || die "claim-slot: --options-json requires a value"; opts="$2"; shift 2 ;;
      *) die "claim-slot: unknown arg $1" ;;
    esac
  done
  is_uint "$attempt" && [ "$attempt" -ge 1 ] && [ "$attempt" -le 2 ] || die "claim-slot: --attempt must be 1 or 2"
  [ -n "$slot" ] && [ -n "$owner" ] && [ -n "$prov" ] && [ -n "$model" ] || die "claim-slot: missing required args"
  af="$d/active_round.json"; [ -f "$af" ] || die "claim-slot: missing $af"
  base_name=$(basename "$d")
  crid="t3-cr:${KEY}:${base_name}:${slot}:a${attempt}"
  atmp="$af.tmp.$$"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $out, $slot, $att, $owner, $prov, $model, $opts, $crid, $now) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    die "round is not active (status=$obj->{status})\n" unless ($obj->{status} // "") eq "active";
    die "owner mismatch: expected $obj->{ownerThreadId}, got $owner\n" unless ($obj->{ownerThreadId} // "") eq $owner;
    my $s = $obj->{slots}{$slot} or die "unknown slot $slot\n";
    my $prev_att = $s->{attempt} // 0;
    my $st = $s->{state} // "unclaimed";
    if ($att == 1) {
      die "CAS failed: slot $slot already claimed (attempt=$prev_att, state=$st)\n" unless $prev_att == 0 && $st eq "unclaimed";
    } else {
      my %term = map { $_ => 1 } qw(completed_invalid failed cancelled interrupted);
      die "CAS failed: retry attempt $att requires previous attempt " . ($att - 1) . " in terminal failure state (got attempt=$prev_att, state=$st)\n"
        unless $prev_att == $att - 1 && $term{$st};
    }
    $s->{attempt} = int($att);
    $s->{state} = "dispatching";
    $s->{providerInstanceId} = $prov;
    $s->{model} = $model;
    $s->{optionsJson} = $opts;
    $s->{clientRequestId} = $crid;
    $s->{taskId} = "";
    $s->{childThreadId} = "";
    $s->{childRunId} = "";
    $s->{resultFile} = "";
    $s->{resultSha256} = "";
    $s->{rawInputSha256} = "";
    $s->{reason} = "";
    $s->{dispatchedAt} = $now;
    $s->{observeScope} = $ARGV[10];
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh $J->pretty->canonical->encode($obj);
    close $oh or die "cannot close $out\n";
  ' -- "$af" "$atmp" "$slot" "$attempt" "$owner" "$prov" "$model" "$opts" "$crid" "$(now_utc)" "$(cr_receipt_scope)" \
    || { rm -f "$atmp"; die "claim-slot CAS failed"; }
  mv "$atmp" "$af" || { rm -f "$atmp"; die "claim-slot: failed replacing $af"; }
  observe_cr slot "$d" "$slot"
  printf 'CLAIMED=%s\nATTEMPT=%s\nCLIENT_REQUEST_ID=%s\n' "$slot" "$attempt" "$crid"
}

cmd_record_dispatch() {
  resolve_paths; ensure_state
  [ $# -ge 1 ] || die "record-dispatch: ROUND_DIR required"
  d=$(validate_round_dir "$1"); shift
  slot=""; attempt=""; owner=""; tid=""; ctid=""; crid=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --slot) [ $# -ge 2 ] || die "record-dispatch: --slot requires a value"; slot="$2"; shift 2 ;;
      --attempt) [ $# -ge 2 ] || die "record-dispatch: --attempt requires a value"; attempt="$2"; shift 2 ;;
      --owner) [ $# -ge 2 ] || die "record-dispatch: --owner requires a value"; owner="$2"; shift 2 ;;
      --task-id) [ $# -ge 2 ] || die "record-dispatch: --task-id requires a value"; tid="$2"; shift 2 ;;
      --child-thread-id) [ $# -ge 2 ] || die "record-dispatch: --child-thread-id requires a value"; ctid="$2"; shift 2 ;;
      --child-run-id) [ $# -ge 2 ] || die "record-dispatch: --child-run-id requires a value"; crid="$2"; shift 2 ;;
      *) die "record-dispatch: unknown arg $1" ;;
    esac
  done
  [ -n "$slot" ] && [ -n "$attempt" ] && [ -n "$owner" ] && [ -n "$tid" ] && [ -n "$ctid" ] || die "record-dispatch: missing required args"
  af="$d/active_round.json"; [ -f "$af" ] || die "record-dispatch: missing $af"
  atmp="$af.tmp.$$"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $out, $slot, $att, $owner, $tid, $ctid, $crid) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    die "round not active\n" unless ($obj->{status} // "") eq "active";
    die "owner mismatch\n" unless ($obj->{ownerThreadId} // "") eq $owner;
    my $s = $obj->{slots}{$slot} or die "unknown slot $slot\n";
    die "CAS failed: expected attempt=$att state=dispatching, got attempt=$s->{attempt} state=$s->{state}\n"
      unless $s->{attempt} == $att && $s->{state} eq "dispatching";
    $s->{state} = "running";
    $s->{taskId} = $tid;
    $s->{childThreadId} = $ctid;
    $s->{childRunId} = $crid;
    # A running heartbeat or a return from waiting reuses this dispatch.
    $s->{observeScope} = $ARGV[8];
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh $J->pretty->canonical->encode($obj);
    close $oh or die "cannot close $out\n";
  ' -- "$af" "$atmp" "$slot" "$attempt" "$owner" "$tid" "$ctid" "$crid" "$(cr_receipt_scope)" \
    || { rm -f "$atmp"; die "record-dispatch CAS failed"; }
  mv "$atmp" "$af" || { rm -f "$atmp"; die "record-dispatch: failed replacing $af"; }
  observe_cr slot "$d" "$slot"
  printf 'RECORDED=%s\nSTATE=running\nTASK_ID=%s\n' "$slot" "$tid"
}

cmd_update_slot() {
  resolve_paths; ensure_state
  [ $# -ge 1 ] || die "update-slot: ROUND_DIR required"
  d=$(validate_round_dir "$1"); shift
  slot=""; attempt=""; owner=""; st=""; reason=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --slot) [ $# -ge 2 ] || die "update-slot: --slot requires a value"; slot="$2"; shift 2 ;;
      --attempt) [ $# -ge 2 ] || die "update-slot: --attempt requires a value"; attempt="$2"; shift 2 ;;
      --owner) [ $# -ge 2 ] || die "update-slot: --owner requires a value"; owner="$2"; shift 2 ;;
      --state) [ $# -ge 2 ] || die "update-slot: --state requires a value"; st="$2"; shift 2 ;;
      --reason) [ $# -ge 2 ] || die "update-slot: --reason requires a value"; reason="$2"; shift 2 ;;
      *) die "update-slot: unknown arg $1" ;;
    esac
  done
  case "$st" in running|waiting|cancel_requested|failed|cancelled|interrupted) ;; *) die "update-slot: invalid --state '$st'" ;; esac
  [ -n "$slot" ] && [ -n "$attempt" ] && [ -n "$owner" ] || die "update-slot: missing required args"
  af="$d/active_round.json"; [ -f "$af" ] || die "update-slot: missing $af"
  atmp="$af.tmp.$$"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $out, $slot, $att, $owner, $st, $reason) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    die "round not active\n" unless ($obj->{status} // "") eq "active";
    die "owner mismatch\n" unless ($obj->{ownerThreadId} // "") eq $owner;
    my $s = $obj->{slots}{$slot} or die "unknown slot $slot\n";
    die "CAS failed: expected attempt=$att, got attempt=$s->{attempt}\n" unless $s->{attempt} == $att;
    my %allowed_from = (
      running          => { dispatching => 1, running => 1, waiting => 1 },
      waiting          => { running => 1, waiting => 1 },
      cancel_requested => { dispatching => 1, running => 1, waiting => 1, cancel_requested => 1 },
      cancelled        => { dispatching => 1, running => 1, waiting => 1, cancel_requested => 1, cancelled => 1 },
      failed           => { dispatching => 1, running => 1, waiting => 1, cancel_requested => 1, failed => 1 },
      interrupted      => { dispatching => 1, running => 1, waiting => 1, cancel_requested => 1, interrupted => 1 },
    );
    die "CAS failed: illegal slot transition '\''$s->{state}'\'' -> '\''$st'\''\n"
      unless $allowed_from{$st}{$s->{state} // ""};
    if ($st =~ /^(?:failed|cancelled|interrupted)$/ && $s->{state} ne $st) {
      $s->{observeScope} = $ARGV[7];
    }
    $s->{state} = $st;
    $s->{reason} = $reason if length $reason;
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh $J->pretty->canonical->encode($obj);
    close $oh or die "cannot close $out\n";
  ' -- "$af" "$atmp" "$slot" "$attempt" "$owner" "$st" "$reason" "$(cr_receipt_scope)" \
    || { rm -f "$atmp"; die "update-slot CAS failed"; }
  mv "$atmp" "$af" || { rm -f "$atmp"; die "update-slot: failed replacing $af"; }
  observe_cr slot "$d" "$slot"
  printf 'SLOT=%s\nATTEMPT=%s\nSLOT_STATE=%s\n' "$slot" "$attempt" "$st"
}

cmd_record_result() {
  resolve_paths; ensure_state
  [ $# -ge 1 ] || die "record-result: ROUND_DIR required"
  d=$(validate_round_dir "$1"); shift
  slot=""; attempt=""; owner=""; infile=""; tid=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --slot) [ $# -ge 2 ] || die "record-result: --slot requires a value"; slot="$2"; shift 2 ;;
      --attempt) [ $# -ge 2 ] || die "record-result: --attempt requires a value"; attempt="$2"; shift 2 ;;
      --owner) [ $# -ge 2 ] || die "record-result: --owner requires a value"; owner="$2"; shift 2 ;;
      --task-id) [ $# -ge 2 ] || die "record-result: --task-id requires a value"; tid="$2"; shift 2 ;;
      --input) [ $# -ge 2 ] || die "record-result: --input requires a value"; infile="$2"; shift 2 ;;
      *) die "record-result: unknown arg $1" ;;
    esac
  done
  [ -n "$slot" ] && [ -n "$attempt" ] && [ -n "$owner" ] && [ -f "$infile" ] && [ ! -L "$infile" ] || die "record-result: missing required args or non-regular/symlink input file"
  is_uint "$attempt" || die "record-result: --attempt must be an integer"
  case "$slot" in
    ""|.|..|*[^A-Za-z0-9._-]*) die "record-result: invalid slot id '$slot'" ;;
  esac
  af="$d/active_round.json"; [ -f "$af" ] || die "record-result: missing $af"

  # 0. Exclusively snapshot input file ONCE into a private 0400 file inside $d so hashing,
  #    parsing, canonicalization, and invalid-input archival all read the EXACT same fixed bytes!
  snap_meta=$(snapshot_regular_file "$infile" "$d" "record-input-${slot}-a${attempt}") || die "record-result: cannot snapshot input file"
  snap_in=$(printf '%s\n' "$snap_meta" | sed -n 's/^SNAP_PATH=//p' | head -n 1)
  snap_in_sha=$(printf '%s\n' "$snap_meta" | sed -n 's/^SNAP_SHA=//p' | head -n 1)

  # 1. Strict CAS & slot-name validation BEFORE running parse-review.pl or writing/deleting ANY file!
  pre_chk=$(perl -MJSON::PP -MDigest::SHA=sha256_hex -e '
    use strict; use warnings;
    my ($af, $slot, $att, $owner, $tid, $infile, $want_sha) = @ARGV;
    die "invalid slot id '\''$slot'\''\n" unless $slot =~ /\A[A-Za-z0-9._-]+\z/ && $slot ne "." && $slot ne "..";
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    die "round not active (status=$obj->{status})\n" unless ($obj->{status} // "") eq "active";
    die "owner mismatch\n" unless ($obj->{ownerThreadId} // "") eq $owner;
    my $s = $obj->{slots}{$slot} or die "unknown slot $slot\n";
    die "CAS failed: stale attempt $att (current=$s->{attempt})\n" unless ($s->{attempt} // 0) == $att;
    if (length $tid && ($s->{taskId} // "") ne $tid) {
      die "CAS failed: taskId mismatch ($tid != " . ($s->{taskId} // "") . ")\n";
    }
    open(my $ifh, "<:raw", $infile) or die "cannot read $infile\n";
    local $/; my $in_bytes = <$ifh>; close $ifh;
    my $in_sha = sha256_hex(defined $in_bytes ? $in_bytes : "");
    die "input snapshot mutated\n" if length($want_sha // "") && $in_sha ne $want_sha;
    my $st = $s->{state} // "";
    if ($st eq "completed_valid" || $st eq "completed_invalid") {
      if (length($s->{rawInputSha256} // "") && $s->{rawInputSha256} eq $in_sha) {
        print "ACTION=dup\nSTATE=$st\nRESULT_FILE=" . ($s->{resultFile} // "") . "\nIN_SHA=$in_sha\n";
        exit 0;
      }
      die "CAS failed: slot $slot already terminal ($st) — refusing overwrite\n";
    }
    die "CAS failed: slot $slot in state '\''$st'\'', expected running or waiting\n"
      unless $st eq "running" || $st eq "waiting";
    print "ACTION=proceed\nIN_SHA=$in_sha\n";
  ' -- "$af" "$slot" "$attempt" "$owner" "$tid" "$snap_in" "$snap_in_sha") || { rm -f -- "$snap_in"; die "record-result CAS failed"; }

  act=$(printf '%s\n' "$pre_chk" | sed -n 's/^ACTION=//p' | head -n 1)
  in_sha=$(printf '%s\n' "$pre_chk" | sed -n 's/^IN_SHA=//p' | head -n 1)
  if [ "$act" = "dup" ]; then
    rm -f -- "$snap_in"
    observe_cr slot "$d" "$slot"
    dup_st=$(printf '%s\n' "$pre_chk" | sed -n 's/^STATE=//p' | head -n 1)
    dup_rf=$(printf '%s\n' "$pre_chk" | sed -n 's/^RESULT_FILE=//p' | head -n 1)
    printf 'DUPLICATE_NOOP=1\nSLOT=%s\nATTEMPT=%s\nSLOT_STATE=%s\nRESULT_FILE=%s\n' "$slot" "$attempt" "$dup_st" "$dup_rf"
    [ "$dup_st" = "completed_valid" ] && return 0 || exit 5
  fi

  # 2. Validate the SINGLE exclusive snapshot into a temporary file inside $d (never re-reading $infile!).
  canon_out="$d/result-${slot}-a${attempt}.json"
  invalid_out="$d/result-${slot}-a${attempt}.invalid.txt"
  tmp_canon="$d/.result-${slot}-a${attempt}.tmp.$$.json"
  tmp_inv="$d/.result-${slot}-a${attempt}.tmp.$$.invalid.txt"
  vout=$(perl "$PARSER" --validate-only "$snap_in" --write-canonical "$tmp_canon")
  vrc=$?
  # Re-verify snapshot digest after parsing so parser & digest are strictly bound to identical bytes!
  post_in_sha=$(perl -MDigest::SHA=sha256_hex -e 'open(my $f, "<:raw", $ARGV[0]) or exit 1; local $/; my $b = <$f>; close $f or exit 1; print sha256_hex(defined $b ? $b : "");' -- "$snap_in") || { rm -f -- "$snap_in" "$tmp_canon"; die "record-result: snapshot verification failed"; }
  [ "$post_in_sha" = "$snap_in_sha" ] || { rm -f -- "$snap_in" "$tmp_canon"; die "record-result: snapshot mutated during validation"; }

  new_st="completed_valid"; err_reason=""; res_path="$canon_out"; staged_art="$tmp_canon"
  if [ "$vrc" -ne 0 ]; then
    rm -f -- "$tmp_canon"
    mv -f -- "$snap_in" "$tmp_inv" || { rm -f -- "$snap_in" "$tmp_inv"; die "cannot stage invalid result"; }
    chmod 0600 -- "$tmp_inv" 2>/dev/null || true
    new_st="completed_invalid"
    err_reason=$(printf '%s\n' "$vout" | sed -n 's/^ERROR=//p' | head -n 1)
    res_path="$invalid_out"
    staged_art="$tmp_inv"
  else
    rm -f -- "$snap_in"
  fi

  # Refuse directory/symlink conflicts at artifact target AND active_round.json BEFORE moving!
  if [ -d "$res_path" ] || [ -L "$res_path" ]; then
    rm -f "$tmp_canon" "$tmp_inv"
    die "record-result: refusing directory or symlink conflict at $res_path"
  fi
  if [ -d "$af" ] || [ -L "$af" ]; then
    rm -f "$tmp_canon" "$tmp_inv"
    die "record-result: refusing directory or symlink conflict at $af"
  fi
  art_sha=$(perl -MDigest::SHA=sha256_hex -e '
    open(my $fh, "<:raw", $ARGV[0]) or exit 1;
    local $/; my $b = <$fh>; close $fh or exit 1;
    print sha256_hex(defined $b ? $b : "");
  ' -- "$staged_art") || { rm -f "$tmp_canon" "$tmp_inv"; die "record-result: cannot hash staged artifact"; }

  # 3. Stage active_round.json, then move artifact, post-verify regular file + byte hash, and commit active_round.json.
  atmp="$af.tmp.$$"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $out, $slot, $att, $owner, $nst, $rpath, $in_sha, $art_sha, $err) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    die "round not active\n" unless ($obj->{status} // "") eq "active";
    die "owner mismatch\n" unless ($obj->{ownerThreadId} // "") eq $owner;
    my $s = $obj->{slots}{$slot} or die "unknown slot $slot\n";
    die "CAS failed: stale attempt $att (current=$s->{attempt})\n" unless $s->{attempt} == $att;
    $s->{state} = $nst;
    $s->{resultFile} = $rpath;
    $s->{resultSha256} = $art_sha;
    $s->{rawInputSha256} = $in_sha;
    $s->{reason} = $err;
    $s->{observeScope} = $ARGV[10];
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh $J->pretty->canonical->encode($obj);
    close $oh or die "cannot close $out\n";
  ' -- "$af" "$atmp" "$slot" "$attempt" "$owner" "$new_st" "$res_path" "$in_sha" "$art_sha" "$err_reason" "$(cr_receipt_scope)" \
    || { rm -f "$atmp" "$tmp_canon" "$tmp_inv"; die "record-result CAS failed"; }

  mv "$staged_art" "$res_path" || { rm -f "$atmp" "$staged_art"; die "record-result: failed moving $res_path"; }
  # Post-move verification: target MUST be a regular non-symlink file with exact expected SHA-256!
  if [ ! -f "$res_path" ] || [ -L "$res_path" ] || [ -d "$res_path" ]; then
    rm -f "$atmp"
    die "record-result: post-move target $res_path is not a regular file"
  fi
  post_sha=$(perl -MDigest::SHA=sha256_hex -e '
    open(my $fh, "<:raw", $ARGV[0]) or exit 1;
    local $/; my $b = <$fh>; close $fh or exit 1;
    print sha256_hex(defined $b ? $b : "");
  ' -- "$res_path") || { rm -f "$atmp"; die "record-result: post-move hash failed on $res_path"; }
  [ "$post_sha" = "$art_sha" ] || { rm -f "$atmp"; die "record-result: post-move byte verification failed on $res_path"; }
  mv "$atmp" "$af" || { rm -f "$atmp"; die "record-result: failed replacing $af"; }
  observe_cr slot "$d" "$slot"

  if [ "$vrc" -ne 0 ]; then
    printf 'SLOT=%s\nATTEMPT=%s\nSLOT_STATE=completed_invalid\nREASON=%s\nRAW=%s\n' "$slot" "$attempt" "$err_reason" "$invalid_out"
    exit 5
  fi
  printf 'SLOT=%s\nATTEMPT=%s\nSLOT_STATE=completed_valid\nRESULT_FILE=%s\n%s\n' "$slot" "$attempt" "$canon_out" "$vout"
}

cmd_round_summary() {
  resolve_paths; ensure_state
  d="${1:-}"
  [ -n "$d" ] || d="$ACTIVE_ROUND"
  [ -n "$d" ] || die "round-summary: no round specified and no active round"
  d=$(validate_round_dir "$d")
  af="$d/active_round.json"; [ -f "$af" ] || die "round-summary: missing $af"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    print "ROUND=$obj->{round}\nPURPOSE=$obj->{purpose}\nMODE=$obj->{mode}\nSTATUS=$obj->{status}\nOWNER=$obj->{ownerThreadId}\n";
    my ($valid, $term_fail, $pending) = (0, 0, 0);
    my %tf = map { $_ => 1 } qw(completed_invalid failed cancelled interrupted);
    for my $k (@{$obj->{slotOrder}}) {
      my $s = $obj->{slots}{$k};
      if ($s->{state} eq "completed_valid") { $valid++; }
      elsif ($tf{$s->{state}}) { $term_fail++; }
      else { $pending++; }
      printf "SLOT| %s\tattempt=%d\tstate=%s\tmodel=%s/%s\ttask=%s\tchild=%s\tresult=%s\n",
        $k, $s->{attempt}, $s->{state}, $s->{providerInstanceId}, $s->{model}, $s->{taskId}, $s->{childThreadId}, $s->{resultFile};
    }
    print "VALID_SLOTS=$valid\nFAILED_SLOTS=$term_fail\nPENDING_SLOTS=$pending\nTOTAL_SLOTS=" . scalar(@{$obj->{slotOrder}}) . "\n";
  ' -- "$af"
}

release_aborted_round() {
  if [ "$ACTIVE_ROUND" = "$1" ]; then
    stmp="$STATE.tmp.$$"
    build_state_file "$stmp" "active_round_dir="
    mv "$stmp" "$STATE" || { rm -f "$stmp"; die "cannot release aborted round"; }
  fi
  observe_cr cancel "$1"
}

# Inspect once after transaction recovery. Only locked commands may finish
# an interrupted release. Diagnostics and the final gate are read-only.
inspect_active_round() {
  ACTIVE_ROUND=$(sget active_round_dir)
  ROUND_BLOCKER=""
  if [ -z "$ACTIVE_ROUND" ] || [ ! -d "$ACTIVE_ROUND" ] || [ -f "$ACTIVE_ROUND/finished" ]; then
    ACTIVE_ROUND=""
    return 0
  fi
  [ "$(validate_round_dir "$ACTIVE_ROUND")" = "$ACTIVE_ROUND" ] || die "invalid active round"
  if perl -MJSON::PP -e '
    open(my $fh, "<:raw", $ARGV[0]) or die "cannot read active round\n";
    local $/; my $round = decode_json(<$fh>);
    exit (($round->{status} // "") =~ /\A(?:drifted|cancelled)\z/ ? 0 : 1);
  ' -- "$ACTIVE_ROUND/active_round.json"; then
    if [ "${1:-}" = recover ]; then
      release_aborted_round "$ACTIVE_ROUND"
    else
      ROUND_BLOCKER="closed review needs recovery — run next first"
    fi
    ACTIVE_ROUND=""
  else
    ROUND_BLOCKER="active round in progress ($ACTIVE_ROUND) — finish or cancel-round first"
  fi
}

# Both explicit cancellation and HEAD drift close the round. Only a new
# transition can assign eligibility or time, including for each slot.
seal_aborted_round() {
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $out, $status, $owner, $reason, $scope, $closed) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    if ($status eq "cancelled") {
      die "owner mismatch\n" unless ($obj->{ownerThreadId} // "") eq $owner;
      die "cannot cancel a closed round: $obj->{status}\n"
        unless $obj->{status} eq "active" || $obj->{status} eq "cancelled";
    }
    if ($obj->{status} eq "active") {
      $obj->{status} = $status;
      $obj->{observeScope} = $scope;
      $obj->{closedMs} = int($closed) if length($scope) && length($closed);
      if ($status eq "cancelled") {
        $obj->{cancelReason} = $reason;
        for my $s (values %{$obj->{slots}}) {
          next unless $s->{state} =~ /^(unclaimed|dispatching|running|waiting|cancel_requested)$/;
          $s->{state} = "cancelled";
          $s->{observeScope} = $scope;
        }
      } else {
        $obj->{driftReason} = $reason;
      }
    }
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh $J->pretty->canonical->encode($obj);
    close $oh or die "cannot close $out\n";
  ' -- "$@" "$(cr_receipt_scope)" "$(cr_receipt_time_ms)"
}

cmd_cancel_round() {
  resolve_paths; ensure_state
  [ $# -ge 1 ] || die "cancel-round: ROUND_DIR required"
  d=$(validate_round_dir "$1"); shift
  owner=""; reason="cancelled"
  while [ $# -gt 0 ]; do
    case "$1" in
      --owner) [ $# -ge 2 ] || die "cancel-round: --owner requires a value"; owner="$2"; shift 2 ;;
      --reason) [ $# -ge 2 ] || die "cancel-round: --reason requires a value"; reason="$2"; shift 2 ;;
      *) die "cancel-round: unknown arg $1" ;;
    esac
  done
  [ -n "$owner" ] || die "cancel-round: --owner required"
  af="$d/active_round.json"; [ -f "$af" ] || die "cancel-round: missing $af"
  atmp="$af.tmp.$$"
  seal_aborted_round "$af" "$atmp" cancelled "$owner" "$reason" || { rm -f "$atmp"; die "cancel-round failed"; }
  mv "$atmp" "$af" || { rm -f "$atmp"; die "cancel-round: failed replacing $af"; }
  release_aborted_round "$d"
  printf 'CANCELLED_ROUND=%s\n' "$d"
}

# Keep refused input for inspection. The round stays active and can be retried.
reject_finish_input() {
  mv -f -- "$snap_merged" "$res" 2>/dev/null && chmod 0600 -- "$res" 2>/dev/null || rm -f -- "$snap_merged"
  rm -f -- "$snap_dism"
  printf 'VERDICT=error\nREASON=%s\nRESULT=%s\n' "$1" "$res"
  exit 5
}

cmd_finish() {
  resolve_paths; ensure_state
  explicit_arg=""; has_explicit=0
  if [ $# -gt 0 ] && [ -n "${1:-}" ] && [ "${1#--}" = "$1" ]; then
    explicit_arg="$1"; has_explicit=1; shift
  fi
  local_impact=""; merged_file=""; partial_reason=""; dismissed_file=""; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --merged) [ $# -ge 2 ] && [ -n "${2:-}" ] || die "finish: --merged requires a non-empty file path"; merged_file="$2"; shift 2 ;;
      --dismissed-findings) [ $# -ge 2 ] && [ -n "${2:-}" ] || die "finish: --dismissed-findings requires a non-empty file path"; dismissed_file="$2"; shift 2 ;;
      --local-impact)
        [ $# -ge 2 ] && [[ "$2" =~ [^[:space:]] ]] && [[ "$2" != *[[:cntrl:]]* ]] ||
          die "finish: --local-impact requires single-line impact and focused-test evidence"
        local_impact="$2"; shift 2 ;;
      --partial-approved) [ $# -ge 2 ] || die "finish: --partial-approved requires a reason"; partial_reason="$2"; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "finish: unknown arg $1" ;;
    esac
  done
  if [ "$has_explicit" = "1" ]; then
    d=$(validate_round_dir "$explicit_arg")
    if [ -f "$d/finished" ]; then
      [ -f "$d/verdict" ] || die "round already finished but verdict missing: $d"
      if [ "$REPLAYED_TX_KIND" != finish ] || [ "$REPLAYED_TX_ROUND" != "$d" ]; then
        observe_cr finish "$d"
      fi
      cat "$d/verdict"
      return 0
    fi
  else
    if [ "$REPLAYED_TX_KIND" = "finish" ] && [ -n "$REPLAYED_TX_ROUND" ] && [ -f "$REPLAYED_TX_ROUND/verdict" ]; then
      cat "$REPLAYED_TX_ROUND/verdict"
      return 0
    fi
    d="$ACTIVE_ROUND"
    [ -n "$d" ] || die "finish: no round dir given and no active round"
    d=$(validate_round_dir "$d")
  fi
  resolve_knobs "$ign_arg"
  load_round_policy "$d"
  if [ -n "$dismissed_file" ] && { [ ! -f "$dismissed_file" ] || [ -L "$dismissed_file" ]; }; then
    die "finish: --dismissed-findings file not found or symlink: $dismissed_file"
  fi

  mode=$(mget "$d" mode); purpose=$(mget "$d" purpose); reviewed=$(mget "$d" reviewed_head); n=$(mget "$d" round)
  is_uint "$n" || die "corrupt round number in $d/meta"
  rs=$(snum rounds_started); lfr=$(snum latest_finished_round)
  if [ "$n" -le "$lfr" ] || [ "$n" -ne "$rs" ]; then
    die "round $n is superseded (rounds_started=$rs, latest_finished_round=$lfr) — refusing out-of-order finish"
  fi

  # Verify slot completion status in active_round.json
  af="$d/active_round.json"; [ -f "$af" ] || die "finish: missing $af"
  slot_meta=$(perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $partial) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    die "round status is $obj->{status}, not active\n" unless ($obj->{status} // "") eq "active";
    my ($valid, $pending, @absent, @vfiles) = (0, 0);
    for my $k (@{$obj->{slotOrder}}) {
      my $s = $obj->{slots}{$k};
      if ($s->{state} eq "completed_valid") { $valid++; push @vfiles, $s->{resultFile} // ""; }
      elsif ($s->{state} =~ /^(unclaimed|dispatching|running|waiting|cancel_requested)$/) { $pending++; }
      else { push @absent, "$k($s->{providerInstanceId}/$s->{model}:$s->{state})"; }
    }
    die "slots still pending ($pending)\n" if $pending > 0;
    die "no valid reviewer results\n" if $valid == 0;
    if (@absent && !length $partial) {
      die "partial failure (" . join(", ", @absent) . ") requires explicit user approval (--partial-approved)\n";
    }
    print "VALID_COUNT=$valid\n";
    print "SINGLE_FILE=" . ($valid == 1 ? $vfiles[0] : "") . "\n";
    print "ABSENT=" . join(",", @absent) . "\n";
  ' -- "$af" "$partial_reason") || die "finish: slot precondition failed"
  valid_cnt=$(printf '%s\n' "$slot_meta" | sed -n 's/^VALID_COUNT=//p' | head -n 1)
  single_slot_file=$(printf '%s\n' "$slot_meta" | sed -n 's/^SINGLE_FILE=//p' | head -n 1)
  slot_chk=$(printf '%s\n' "$slot_meta" | sed -n 's/^ABSENT=//p' | head -n 1)

  if [ -z "$merged_file" ]; then
    if [ "$valid_cnt" = "1" ] && [ -n "$single_slot_file" ] && [ -f "$single_slot_file" ] && [ ! -L "$single_slot_file" ]; then
      merged_file="$single_slot_file"
    else
      die "finish: --merged <json-file> is required (unless single valid reviewer slot is auto-consumed)"
    fi
  fi
  [ -f "$merged_file" ] && [ ! -L "$merged_file" ] || die "finish: --merged file not found or symlink: $merged_file"

  # Drift checks (fail-closed)
  head=$(git rev-parse HEAD) || { printf 'VERDICT=error\nREASON=cannot resolve HEAD\n'; exit 5; }
  drift=""
  cur_hm=""; cur_tf=""
  exp_hm=$(mget "$d" head_moves); exp_tf=$(mget "$d" tree_fp)
  if [ "$head" != "$reviewed" ]; then
    drift=head-moved
  else
    if [ -n "$exp_hm" ]; then
      cur_hm=$(head_moves) || { printf 'VERDICT=error\nREASON=could not read HEAD reflog for drift check\n'; exit 5; }
      [ "$exp_hm" = "$cur_hm" ] || drift=head-moved-and-returned
    fi
    if [ -z "$drift" ] && [ -n "$exp_tf" ]; then
      cur_tf=$(tree_fp_v2) || { printf 'VERDICT=error\nREASON=could not snapshot working tree for drift check\n'; exit 5; }
      [ "$exp_tf" = "$cur_tf" ] || drift=tree-changed
    fi
  fi
  if [ -n "$drift" ]; then
    # Mark round drifted and clear active_round_dir so next run does not loop in PURPOSE=resume!
    atmp="$af.tmp.$$"
    seal_aborted_round "$af" "$atmp" drifted "" "$drift" && mv "$atmp" "$af" || {
      rm -f "$atmp"; die "finish: could not seal drifted round"
    }
    release_aborted_round "$d"
    printf 'VERDICT=head-drift\nREASON=%s\nREVIEWED_HEAD=%s\nHEAD=%s\n' "$drift" "$reviewed" "$head"
    exit 3
  fi

  # Exclusively snapshot merged input (and optional dismissed-findings) ONCE into private 0400 files inside $d
  # so parsing, slot-binding verification, and archival ALL consume the EXACT same fixed bytes (zero TOCTOU!).
  res="$d/merged-result.json"
  dism_archive="$d/dismissed-findings.json"
  if [ -d "$res" ] || [ -L "$res" ]; then
    printf 'VERDICT=error\nREASON=refusing directory or symlink at %s\n' "$res"
    exit 5
  fi
  if [ -n "$dismissed_file" ] && { [ -d "$dism_archive" ] || [ -L "$dism_archive" ]; }; then
    printf 'VERDICT=error\nREASON=refusing directory or symlink at %s\n' "$dism_archive"
    exit 5
  fi
  sm_meta=$(snapshot_regular_file "$merged_file" "$d" "finish-merged") || die "cannot snapshot merged result"
  snap_merged=$(printf '%s\n' "$sm_meta" | sed -n 's/^SNAP_PATH=//p' | head -n 1)
  snap_merged_sha=$(printf '%s\n' "$sm_meta" | sed -n 's/^SNAP_SHA=//p' | head -n 1)
  snap_dism=""; snap_dism_sha=""
  if [ -n "$dismissed_file" ]; then
    sd_meta=$(snapshot_regular_file "$dismissed_file" "$d" "finish-dismissed") || { rm -f -- "$snap_merged"; die "cannot snapshot dismissed findings"; }
    snap_dism=$(printf '%s\n' "$sd_meta" | sed -n 's/^SNAP_PATH=//p' | head -n 1)
    snap_dism_sha=$(printf '%s\n' "$sd_meta" | sed -n 's/^SNAP_SHA=//p' | head -n 1)
  fi

  parsed=$(perl "$PARSER" --validate-only "$snap_merged" --allow-sources)
  prc=$?
  # Re-verify snapshot digest immediately after parsing so parser & verification read identical fixed bytes!
  mid_msha=$(perl -MDigest::SHA=sha256_hex -e 'exit 1 if -l $ARGV[0] || !-f $ARGV[0]; open(my $f, "<:raw", $ARGV[0]) or exit 1; local $/; my $b = <$f>; close $f or exit 1; print sha256_hex(defined $b ? $b : "");' -- "$snap_merged") || { rm -f -- "$snap_merged" "$snap_dism"; die "finish: merged snapshot unreadable after parse"; }
  if [ "$mid_msha" != "$snap_merged_sha" ]; then
    rm -f -- "$snap_merged" "$snap_dism"
    printf 'VERDICT=error\nREASON=merged snapshot mutated during parse\nRESULT=%s\n' "$res"
    exit 5
  fi
  [ "$prc" -eq 0 ] || reject_finish_input "$(printf '%s\n' "$parsed" | sed -n 's/^ERROR=//p')"

  # Enforce strict per-finding & per-proposal identity-bound slot-to-merged integrity on the EXACT same snapshot!
  # Then let CRSeverity.pm judge the bound evidence. A failure there is a retryable error like any other.
  bound=$(perl -I "$HERE" -MJSON::PP -MDigest::SHA=sha256_hex -MEncode -MCwd=abs_path -e '
    use strict; use warnings;
    my ($af, $round_dir, $merged_path, $skip_p3, $mode, $dismissed_path, $want_msha, $want_dsha, $tier, $root, $reviewed) = @ARGV;
    my $J = JSON::PP->new->utf8;
    my $JC = JSON::PP->new->utf8->canonical;
    my %rank = (P0 => 4, P1 => 3, P2 => 2, P3 => 1);
    my $is_blocking = sub {
      my ($sev) = @_;
      return 1 if $sev eq "P0" || $sev eq "P1" || $sev eq "P2";
      return ($skip_p3 eq "0" && $sev eq "P3") ? 1 : 0;
    };

    # Strict typed JSON parser (rejects numbers/booleans masquerading as strings and duplicate keys).
    my $parse_typed_json = sub {
      my ($raw, $label) = @_;
      my $src = eval { Encode::decode("UTF-8", $raw, Encode::FB_CROAK | Encode::LEAVE_SRC) };
      die "invalid UTF-8 JSON in $label\n" if $@ || !defined $src;
      my ($pos, $len) = (0, length($src));
      my $skip_ws = sub { $pos++ while $pos < $len && substr($src, $pos, 1) =~ /[ \t\r\n]/; };
      my ($p_str, $p_val);
      $p_str = sub {
        substr($src, $pos, 1) eq "\"" or die "expected string in $label\n";
        $pos++; my $s = "";
        while ($pos < $len) {
          my $c = substr($src, $pos, 1);
          if ($c eq "\"") { $pos++; return ["str", $s]; }
          if ($c eq "\\") {
            $pos++; $pos < $len or die "unterminated escape in $label\n";
            my $e = substr($src, $pos++, 1);
            if    ($e eq "\"") { $s .= "\""; } elsif ($e eq "\\") { $s .= "\\"; }
            elsif ($e eq "/")  { $s .= "/"; }  elsif ($e eq "b")  { $s .= "\b"; }
            elsif ($e eq "f")  { $s .= "\f"; } elsif ($e eq "n")  { $s .= "\n"; }
            elsif ($e eq "r")  { $s .= "\r"; } elsif ($e eq "t")  { $s .= "\t"; }
            elsif ($e eq "u") {
              $pos + 4 <= $len or die "truncated \\u in $label\n";
              my $hx = substr($src, $pos, 4); $hx =~ /\A[0-9a-fA-F]{4}\z/ or die "bad \\u in $label\n";
              $pos += 4; my $cp = hex($hx);
              if ($cp >= 0xD800 && $cp <= 0xDBFF) {
                ($pos + 6 <= $len && substr($src, $pos, 2) eq "\\u") or die "bad surrogate in $label\n";
                my $hx2 = substr($src, $pos + 2, 4); $hx2 =~ /\A[0-9a-fA-F]{4}\z/ or die "bad surrogate in $label\n";
                my $cp2 = hex($hx2); ($cp2 >= 0xDC00 && $cp2 <= 0xDFFF) or die "bad surrogate in $label\n";
                $pos += 6; $cp = 0x10000 + (($cp - 0xD800) << 10) + ($cp2 - 0xDC00);
              } elsif ($cp >= 0xDC00 && $cp <= 0xDFFF) { die "unpaired low surrogate in $label\n"; }
              $s .= chr($cp);
            } else { die "invalid escape \\$e in $label\n"; }
          } else {
            die "unescaped control char in $label\n" if ord($c) < 0x20;
            $s .= $c; $pos++;
          }
        }
        die "unterminated string in $label\n";
      };
      $p_val = sub {
        $skip_ws->(); $pos < $len or die "unexpected EOF in $label\n";
        my $c = substr($src, $pos, 1);
        return $p_str->() if $c eq "\"";
        if ($c eq "{") {
          $pos++; my %o; $skip_ws->();
          if ($pos < $len && substr($src, $pos, 1) eq "}") { $pos++; return ["obj", \%o]; }
          while (1) {
            $skip_ws->();
            ($pos < $len && substr($src, $pos, 1) eq "\"") or die "expected key in $label\n";
            my $k = $p_str->()->[1];
            die "duplicate JSON key '\''$k'\'' in $label\n" if exists $o{$k};
            $skip_ws->(); ($pos < $len && substr($src, $pos, 1) eq ":") or die "expected : in $label\n";
            $pos++; $o{$k} = $p_val->();
            $skip_ws->(); $pos < $len or die "unterminated object in $label\n";
            my $sep = substr($src, $pos, 1);
            if ($sep eq "}") { $pos++; return ["obj", \%o]; }
            $sep eq "," or die "expected , or } in $label\n"; $pos++;
          }
        }
        if ($c eq "[") {
          $pos++; my @a; $skip_ws->();
          if ($pos < $len && substr($src, $pos, 1) eq "]") { $pos++; return ["arr", \@a]; }
          while (1) {
            push @a, $p_val->();
            $skip_ws->(); $pos < $len or die "unterminated array in $label\n";
            my $sep = substr($src, $pos, 1);
            if ($sep eq "]") { $pos++; return ["arr", \@a]; }
            $sep eq "," or die "expected , or ] in $label\n"; $pos++;
          }
        }
        if (substr($src, $pos, 4) eq "true")  { $pos += 4; return ["bool", 1]; }
        if (substr($src, $pos, 5) eq "false") { $pos += 5; return ["bool", 0]; }
        if (substr($src, $pos, 4) eq "null")  { $pos += 4; return ["null", undef]; }
        my $rest = substr($src, $pos);
        if ($rest =~ /\A(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)/) {
          $pos += length($1); return ["num", $1];
        }
        die "invalid JSON token in $label\n";
      };
      my $root = $p_val->();
      $skip_ws->();
      die "trailing data in $label\n" if $pos < $len;
      return $root;
    };

    my $rdir_real = abs_path($round_dir) // die "cannot resolve round dir\n";
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $ar = $J->decode(<$fh>); close $fh;
    open(my $mfh, "<:raw", $merged_path) or die "cannot read $merged_path\n"; local $/; my $mbytes = <$mfh>; close $mfh;
    die "merged snapshot mutated mid-verification\n" if length($want_msha // "") && sha256_hex($mbytes) ne $want_msha;
    my $merged = $J->decode($mbytes);

    my @valid_slots;
    for my $k (@{$ar->{slotOrder}}) {
      my $s = $ar->{slots}{$k};
      next unless ($s->{state} // "") eq "completed_valid";
      my $rf = $s->{resultFile} // "";
      die "valid slot $k missing resultFile\n" unless length($rf) && -f $rf && !-l $rf;
      my $rf_real = abs_path($rf) // die "cannot resolve resultFile for slot $k\n";
      die "slot $k resultFile escapes round dir\n" unless index($rf_real, "$rdir_real/") == 0;
      open(my $sfh, "<:raw", $rf) or die "cannot read slot $k resultFile\n"; local $/; my $sbytes = <$sfh>; close $sfh;
      if (length($s->{resultSha256} // "") && sha256_hex($sbytes) ne $s->{resultSha256}) {
        die "slot $k canonical resultFile digest mismatch (tampered on disk)\n";
      }
      my $sobj = eval { $J->decode($sbytes) };
      die "slot $k canonical resultFile invalid JSON\n" if $@ || ref $sobj ne "HASH";
      push @valid_slots, { slot => $k, meta => $s, obj => $sobj };
    }

    my $strip_sources = sub {
      my ($o) = @_;
      my $copy = {
        summary => $o->{summary},
        verdict => $o->{verdict},
        findings => [ map { my %x = %$_; delete @x{qw(sources merged_from merge_rationale)}; \%x } @{$o->{findings} || []} ],
        step_back => [ map { my %x = %$_; delete @x{qw(sources merged_from merge_rationale)}; \%x } @{$o->{step_back} || []} ],
        out_of_scope => [ map { my %x = %$_; delete $x{sources}; \%x } @{$o->{out_of_scope} || []} ],
      };
      return $JC->encode($copy);
    };

    # Runs only after binding. $contributors->[$i] lists the slot findings behind merged finding $i.
    my $classify = sub {
      my ($contributors) = @_;
      return unless $tier eq "ui-light";
      require CRSeverity;
      my @indices = CRSeverity::test_only_indices(
        root => $root, commit => $reviewed, merged => $merged->{findings}, contributors => $contributors,
        reported => [ map { @{$_->{obj}{findings} || []} } @valid_slots ]);
      print "TEST_ONLY=", join(",", @indices), "\n";
    };

    if (@valid_slots == 1) {
      die "single-reviewer round does not allow --dismissed-findings\n"
        if defined $dismissed_path && length $dismissed_path;
      my $vs = $valid_slots[0];
      if ($strip_sources->($merged) ne $strip_sources->($vs->{obj})) {
        die "single-reviewer merged JSON does not match recorded canonical slot result ($vs->{slot})\n";
      }
      $classify->([ map { [$_] } @{$vs->{obj}{findings} || []} ]);
      exit 0;
    }

    # Map valid slots by slot name and unique provider/model tag BEFORE parsing dismissals so ambiguous tags fail closed.
    my %slot_by_name;
    my %slots_by_mtag;
    for my $vs (@valid_slots) {
      my $mtag = "$vs->{meta}{providerInstanceId}/$vs->{meta}{model}";
      $vs->{mtag} = $mtag;
      $slot_by_name{$vs->{slot}} = $vs;
      push @{$slots_by_mtag{$mtag}}, $vs;
    }
    my $resolve_slot = sub {
      my ($ref, $ctx) = @_;
      return $slot_by_name{$ref} if exists $slot_by_name{$ref};
      if (exists $slots_by_mtag{$ref}) {
        die "$ctx cites ambiguous model tag '\''$ref'\'' — use explicit slot id\n"
          if @{$slots_by_mtag{$ref}} > 1;
        return $slots_by_mtag{$ref}[0];
      }
      die "$ctx cites unknown or non-valid slot '\''$ref'\''\n";
    };

    # Multi-reviewer council: load optional evidenced --dismissed-findings with STRICT typed JSON string validation!
    my @dismissed;
    if (defined $dismissed_path && length $dismissed_path) {
      open(my $dfh, "<:raw", $dismissed_path) or die "cannot read --dismissed-findings\n"; local $/; my $draw = <$dfh>; close $dfh;
      die "--dismissed-findings snapshot mutated\n" if length($want_dsha // "") && sha256_hex($draw) ne $want_dsha;
      my $droot = eval { $parse_typed_json->($draw, "--dismissed-findings") };
      die "--dismissed-findings invalid JSON: $@\n" if $@ || ref($droot) ne "ARRAY" || $droot->[0] ne "arr";
      my $idx = 0;
      for my $dn (@{$droot->[1]}) {
        $idx++;
        die "--dismissed-findings[$idx] must be object\n" unless $dn->[0] eq "obj";
        my $dh = $dn->[1];
        for my $req (qw(slot title severity code_evidence)) {
          die "--dismissed-findings[$idx].$req must be non-empty JSON string\n"
            unless exists $dh->{$req} && $dh->{$req}[0] eq "str" && $dh->{$req}[1] =~ /\S/;
        }
        my $sev = $dh->{severity}[1];
        die "--dismissed-findings[$idx].severity invalid\n" unless exists $rank{$sev};
        my $reo = "";
        if (exists $dh->{reopens} && $dh->{reopens}[0] ne "null") {
          die "--dismissed-findings[$idx].reopens must be a JSON string\n" unless $dh->{reopens}[0] eq "str";
          $reo = $dh->{reopens}[1];
        }
        my $d_index = undef;
        if (exists $dh->{index} && $dh->{index}[0] ne "null") {
          die "--dismissed-findings[$idx].index must be a non-negative integer\n"
            unless $dh->{index}[0] eq "num" && defined($dh->{index}[1]) && $dh->{index}[1] =~ /\A(?:0|[1-9][0-9]*)\z/;
          $d_index = int($dh->{index}[1]);
        }
        my $d_so = $resolve_slot->($dh->{slot}[1], "--dismissed-findings[$idx].slot");
        push @dismissed, {
          slot          => $dh->{slot}[1],
          canon_slot    => $d_so->{slot},
          title         => $dh->{title}[1],
          severity      => $sev,
          code_evidence => $dh->{code_evidence}[1],
          reopens       => $reo,
          index         => $d_index,
        };
      }
    }

    my @dism_used = (0) x scalar(@dismissed);
    my $consume_dismissal = sub {
      my ($slot, $model_tag, $f, $f_idx) = @_;
      for my $pass (0, 1) {
        for my $idx (0 .. $#dismissed) {
          next if $dism_used[$idx];
          my $d = $dismissed[$idx];
          if ($pass == 0) {
            next unless defined($d->{index}) && defined($f_idx) && $d->{index} == $f_idx;
          } else {
            next if defined($d->{index});
          }
          next unless $d->{canon_slot} eq $slot;
          next unless $d->{severity} eq $f->{severity};
          next unless $d->{title} eq $f->{title};
          my $f_reo = $f->{reopens} // "";
          my $d_reo = $d->{reopens} // "";
          if (length($f_reo) || length($d_reo)) {
            next unless $d_reo eq $f_reo;
          }
          $dism_used[$idx] = 1;
          return 1;
        }
      }
      return 0;
    };

    my $norm = sub {
      my ($s) = @_;
      $s = defined $s ? lc($s) : "";
      $s =~ s/\A\s+|\s+\z//g;
      $s =~ s/\s+/ /g;
      return $s;
    };

    my $norm_loc = sub {
      my ($s) = @_;
      $s = defined $s ? $s : "";
      $s =~ s/\A\s+|\s+\z//g;
      return $s;
    };

    my $finding_locs = sub {
      my ($f) = @_;
      my %locs;
      for my $raw (($f->{location} // ""), @{$f->{instances} || []}) {
        my $n = $norm_loc->($raw);
        $locs{$n} = 1 if length $n;
      }
      return \%locs;
    };

    my $locs_overlap = sub {
      my ($la, $lb) = @_;
      for my $k (keys %$la) {
        return 1 if $lb->{$k};
      }
      return 0;
    };

    my $text_matches = sub {
      my ($a, $b) = @_;
      my ($na, $nb) = ($norm->($a), $norm->($b));
      return 0 unless length($na) && length($nb);
      return 1 if $na eq $nb;
      my ($short, $long) = (length($na) <= length($nb)) ? ($na, $nb) : ($nb, $na);
      my $min_len = ($short =~ /[^\x00-\x7f]/) ? 4 : 6;
      return 0 if length($short) < $min_len;
      return 0 if length($nb) < length($na) && (length($nb) * 2 < length($na));
      if ($short =~ /[^\x00-\x7f]/) {
        return index($long, $short) >= 0 ? 1 : 0;
      }
      return ($long =~ /(?:\A|[^a-z0-9])\Q$short\E(?:[^a-z0-9]|\z)/) ? 1 : 0;
    };

    my $extract_tokens = sub {
      my ($text) = @_;
      my $n = $norm->($text);
      my %tok;
      my %stop = map { $_ => 1 } qw(
        this that with from into over under when where what which while have been were will would
        could should must does done make made used using only also more most very just than then
        they them their there these those here some such each same both onto about after
        before between through during without within across against along around
        code file line function method class check error issue problem change update fix
      );
      while ($n =~ /([a-z0-9_]{3,})/g) {
        my $w = $1;
        next if $stop{$w};
        $tok{"w:$w"} = 1;
      }
      while ($n =~ /([^\x00-\x7f]+)/g) {
        my $run = $1;
        $run =~ s/[\p{P}\p{S}\s]+//g;
        my $rl = length($run);
        if ($rl == 1) {
          $tok{"c:$run"} = 1;
        } elsif ($rl >= 2) {
          for my $k (0 .. $rl - 2) {
            $tok{"c:" . substr($run, $k, 2)} = 1;
          }
        }
      }
      return \%tok;
    };

    my $corresponds = sub {
      my ($orig_str, $merged_str) = @_;
      return 1 if $text_matches->($orig_str, $merged_str);
      my $ta = $extract_tokens->($orig_str);
      my $tb = $extract_tokens->($merged_str);
      my $na = scalar(keys %$ta);
      return 0 unless $na > 0;
      my $shared = 0;
      for my $k (keys %$ta) {
        $shared++ if $tb->{$k};
      }
      my $need = ($na >= 2) ? 2 : 1;
      return ($shared >= $need) ? 1 : 0;
    };

    my $finding_corresponds = sub {
      my ($orig, $mf, $is_cross_slot) = @_;
      if ($is_cross_slot) {
        return 1 if $text_matches->($orig->{pattern}, $mf->{pattern});
        return $corresponds->(
          join(" ", $orig->{pattern} // "", $orig->{fix} // ""),
          join(" ", $mf->{pattern}   // "", $mf->{fix}   // "")
        );
      }
      return 1 if $text_matches->($orig->{title}, $mf->{title})
               || $text_matches->($orig->{pattern}, $mf->{pattern});
      return $corresponds->(
        join(" ", $orig->{title} // "", $orig->{pattern} // "", $orig->{fix} // ""),
        join(" ", $mf->{title}   // "", $mf->{pattern}   // "", $mf->{fix}   // "")
      );
    };

    my $sb_corresponds = sub {
      my ($orig, $msb) = @_;
      return $corresponds->($orig->{approach_change} // "", $msb->{approach_change} // "");
    };

    my @m_findings = @{$merged->{findings} || []};
    my @m_sbs      = @{$merged->{step_back} || []};
    my (%claimed_f, %claimed_blocking_f, %claimed_sb, @contributors);

    # 1. Validate explicit merged_from[] provenance, location/instance union, and root-cause correspondence on findings[].
    for my $mi (0 .. $#m_findings) {
      my $mf = $m_findings[$mi];
      my $mfrom = $mf->{merged_from};
      die "merged findings[$mi] requires non-empty merged_from[] provenance in multi-reviewer council mode\n"
        unless ref($mfrom) eq "ARRAY" && @$mfrom >= 1;
      my $srcs = $mf->{sources};
      die "merged findings[$mi] requires non-empty sources[] in multi-reviewer council mode\n"
        unless ref($srcs) eq "ARRAY" && @$srcs >= 1;
      my $mf_locs = $finding_locs->($mf);
      my $mrk = $rank{$mf->{severity}} // 0;
      my %in_this_item;
      for my $ri (0 .. $#$mfrom) {
        my $ref = $mfrom->[$ri];
        my $so  = $resolve_slot->($ref->{slot}, "findings[$mi].merged_from[$ri]");
        my $sn  = $so->{slot};
        my $idx = $ref->{index};
        my $s_findings = $so->{obj}{findings} || [];
        die "findings[$mi].merged_from[$ri].index ($idx) out of bounds for slot $sn\n"
          unless defined($idx) && $idx =~ /\A(?:0|[1-9][0-9]*)\z/ && $idx < scalar(@$s_findings);
        die "findings[$mi].merged_from cites slot $sn more than once (cannot collapse multiple findings from one slot)\n"
          if $in_this_item{$sn}++;
        my $ckey = "$sn\0$idx";
        die "slot $sn findings[$idx] is claimed by more than one merged finding (duplicate substitution forbidden)\n"
          if $claimed_f{$ckey}++;
        my $orig = $s_findings->[$idx];
        push @{$contributors[$mi]}, $orig;
        my $ork  = $rank{$orig->{severity}} // 0;
        die "findings[$mi] severity ($mf->{severity}) downgrades slot $sn findings[$idx] ($orig->{severity})\n"
          if $mrk < $ork;
        my $oreo = $orig->{reopens} // "";
        if (length $oreo) {
          die "findings[$mi] drops or alters reopens '\''$oreo'\'' from slot $sn findings[$idx]\n"
            unless ($mf->{reopens} // "") eq $oreo;
        }
        my $olocs = $finding_locs->($orig);
        for my $loc (sort keys %$olocs) {
          die "findings[$mi] omits location/instance '\''$loc'\'' from slot $sn findings[$idx]\n"
            unless $mf_locs->{$loc};
        }
        if (!(length($oreo) && ($mf->{reopens} // "") eq $oreo)) {
          die "findings[$mi] lacks root-cause correspondence with slot $sn findings[$idx] (\x27$orig->{title}\x27)\n"
            unless $finding_corresponds->($orig, $mf, scalar(@$mfrom) >= 2 ? 1 : 0);
        }
        $claimed_blocking_f{$ckey} = 1 if $is_blocking->($mf->{severity});
      }
      if (@$mfrom >= 2) {
        die "findings[$mi] merges " . scalar(@$mfrom) . " slots and requires non-empty merge_rationale\n"
          unless defined($mf->{merge_rationale}) && $mf->{merge_rationale} =~ /\S/;
      }
      my %src_slots;
      for my $s (@$srcs) {
        my $so = $resolve_slot->($s, "findings[$mi].sources");
        $src_slots{$so->{slot}} = 1;
      }
      for my $sn (keys %in_this_item) {
        die "findings[$mi].sources omits contributing slot $sn from merged_from[]\n" unless $src_slots{$sn};
      }
      for my $sn (keys %src_slots) {
        die "findings[$mi].sources cites slot $sn not present in merged_from[]\n" unless $in_this_item{$sn};
      }
    }

    # 2. Validate explicit merged_from[] provenance, class union, and approach_change correspondence on step_back[].
    for my $si (0 .. $#m_sbs) {
      my $msb = $m_sbs[$si];
      my $mfrom = $msb->{merged_from};
      die "merged step_back[$si] requires non-empty merged_from[] provenance in multi-reviewer council mode\n"
        unless ref($mfrom) eq "ARRAY" && @$mfrom >= 1;
      my $srcs = $msb->{sources};
      die "merged step_back[$si] requires non-empty sources[] in multi-reviewer council mode\n"
        unless ref($srcs) eq "ARRAY" && @$srcs >= 1;
      my %got_cls = map { $_ => 1 } @{$msb->{classes} || []};
      my %in_this_item;
      for my $ri (0 .. $#$mfrom) {
        my $ref = $mfrom->[$ri];
        my $so  = $resolve_slot->($ref->{slot}, "step_back[$si].merged_from[$ri]");
        my $sn  = $so->{slot};
        my $idx = $ref->{index};
        my $s_sbs = $so->{obj}{step_back} || [];
        die "step_back[$si].merged_from[$ri].index ($idx) out of bounds for slot $sn\n"
          unless defined($idx) && $idx =~ /\A(?:0|[1-9][0-9]*)\z/ && $idx < scalar(@$s_sbs);
        die "step_back[$si].merged_from cites slot $sn more than once (cannot collapse multiple proposals from one slot)\n"
          if $in_this_item{$sn}++;
        my $ckey = "$sn\0$idx";
        die "slot $sn step_back[$idx] is claimed by more than one merged proposal (duplicate substitution forbidden)\n"
          if $claimed_sb{$ckey}++;
        my $orig = $s_sbs->[$idx];
        for my $c (@{$orig->{classes} || []}) {
          die "step_back[$si] omits class '\''$c'\'' from slot $sn step_back[$idx]\n" unless $got_cls{$c};
        }
        die "step_back[$si].approach_change does not correspond to slot $sn step_back[$idx] (\x27$orig->{name}\x27)\n"
          unless $sb_corresponds->($orig, $msb);
      }
      if (@$mfrom >= 2) {
        die "step_back[$si] merges " . scalar(@$mfrom) . " slots and requires non-empty merge_rationale\n"
          unless defined($msb->{merge_rationale}) && $msb->{merge_rationale} =~ /\S/;
      }
      my %src_slots;
      for my $s (@$srcs) {
        my $so = $resolve_slot->($s, "step_back[$si].sources");
        $src_slots{$so->{slot}} = 1;
      }
      for my $sn (keys %in_this_item) {
        die "step_back[$si].sources omits contributing slot $sn from merged_from[]\n" unless $src_slots{$sn};
      }
      for my $sn (keys %src_slots) {
        die "step_back[$si].sources cites slot $sn not present in merged_from[]\n" unless $in_this_item{$sn};
      }
    }

    # Reject explicit-index dismissals pointing to already-claimed findings (contradictory claim + dismiss).
    for my $d (@dismissed) {
      next unless defined $d->{index};
      my $ck = "$d->{canon_slot}\0$d->{index}";
      die "contradictory --dismissed-findings: slot $d->{canon_slot} findings[$d->{index}] is already claimed in merged findings[]\n"
        if $claimed_f{$ck};
    }

    # 3. Verify 100% coverage of EVERY undismissed blocking finding and EVERY step_back[] proposal across all valid slots.
    my @unaccounted;
    for my $vs (@valid_slots) {
      my $sn   = $vs->{slot};
      my $mtag = $vs->{mtag};
      my $s_findings = $vs->{obj}{findings} || [];
      for my $idx (0 .. $#$s_findings) {
        my $f = $s_findings->[$idx];
        next unless $is_blocking->($f->{severity});
        next if $claimed_blocking_f{"$sn\0$idx"};
        next if $consume_dismissal->($sn, $mtag, $f, $idx);
        push @unaccounted, "slot $sn ($mtag) blocking finding[$idx] ($f->{severity}:$f->{title}) not claimed by any merged blocking finding via merged_from[] without evidenced --dismissed-findings";
      }
      my $s_sbs = $vs->{obj}{step_back} || [];
      for my $idx (0 .. $#$s_sbs) {
        my $sb = $s_sbs->[$idx];
        if (!$claimed_sb{"$sn\0$idx"}) {
          push @unaccounted, "slot $sn ($mtag) step_back[$idx] ($sb->{name}) not claimed by any merged step_back[] via merged_from[]";
        }
      }
    }
    if (@unaccounted) {
      die join("; ", @unaccounted) . "\n";
    }
    $classify->(\@contributors);
  ' -- "$af" "$d" "$snap_merged" "$SKIP_P3" "$mode" "$snap_dism" "$snap_merged_sha" "$snap_dism_sha" "$ROUND_TIER" "$ROOT" "$reviewed" 2>&1)
  brc=$?
  [ "$brc" -eq 0 ] || reject_finish_input "$(printf '%s' "$bound" | tr '\n' ' ')"
  test_only=$(printf '%s\n' "$bound" | sed -n 's/^TEST_ONLY=//p')

  # Render the effective result once, into the transaction. Replay publishes it.
  # Clear the files of an earlier attempt first.
  tx_dir="$d/tx"
  [ ! -L "$tx_dir" ] && mkdir -p "$tx_dir" || die "cannot create $tx_dir"
  frag="$tx_dir/ledger-fragment.md"; md="$tx_dir/review.md"
  rm -f -- "$frag" "$md" || die "cannot clear $tx_dir"
  set --
  [ -z "$test_only" ] || set -- --reclassify "$test_only"
  parsed=$(perl "$PARSER" "$snap_merged" "$(snum next_class_id)" "$LEDGER" "$frag" "$md" --allow-sources "$@") ||
    reject_finish_input "$(printf '%s\n' "$parsed" | sed -n 's/^ERROR=//p')"

  # Atomically commit the exact verified private snapshot (owner-only 0600) to $res (and dismissed-findings.json) + post-verify!
  if [ -d "$res" ] || [ -L "$res" ]; then
    rm -f -- "$snap_merged" "$snap_dism"
    printf 'VERDICT=error\nREASON=refusing directory or symlink at %s\n' "$res"
    exit 5
  fi
  mv -f -- "$snap_merged" "$res" || { rm -f -- "$snap_merged" "$snap_dism"; die "cannot commit merged result to $res"; }
  chmod 0600 -- "$res" 2>/dev/null || true
  post_msha=$(perl -MDigest::SHA=sha256_hex -e '
    exit 1 if -l $ARGV[0] || !-f $ARGV[0];
    open(my $fh, "<:raw", $ARGV[0]) or exit 1;
    local $/; my $b = <$fh>; close $fh or exit 1;
    print sha256_hex(defined $b ? $b : "");
  ' -- "$res") || { rm -f -- "$snap_dism"; die "finish: post-move hash failed on $res"; }
  [ "$post_msha" = "$snap_merged_sha" ] || { rm -f -- "$snap_dism"; die "finish: post-move byte verification failed on $res"; }
  if [ -n "$snap_dism" ]; then
    if [ -d "$dism_archive" ] || [ -L "$dism_archive" ]; then
      rm -f -- "$snap_dism"
      die "finish: refusing directory or symlink at $dism_archive"
    fi
    mv -f -- "$snap_dism" "$dism_archive" || { rm -f -- "$snap_dism"; die "cannot archive dismissed findings"; }
    chmod 0600 -- "$dism_archive" 2>/dev/null || true
    post_dsha=$(perl -MDigest::SHA=sha256_hex -e '
      exit 1 if -l $ARGV[0] || !-f $ARGV[0];
      open(my $fh, "<:raw", $ARGV[0]) or exit 1;
      local $/; my $b = <$fh>; close $fh or exit 1;
      print sha256_hex(defined $b ? $b : "");
    ' -- "$dism_archive") || die "finish: post-move hash failed on $dism_archive"
    [ "$post_dsha" = "$snap_dism_sha" ] || die "finish: post-move byte verification failed on $dism_archive"
  fi
  pv() { printf '%s\n' "$parsed" | sed -n "s/^$1=//p"; }
  c0=$(pv P0); c1=$(pv P1); c2=$(pv P2); c3=$(pv P3); total=$(pv TOTAL)
  new=$(pv NEW); reo=$(pv REOPENED); nxt=$(pv NEXT); reclassified=$(pv RECLASSIFIED)
  bp0=$(pv BLOCKING_P0); bp1=$(pv BLOCKING_P1); bp2=$(pv BLOCKING_P2); bp3=$(pv BLOCKING_P3)
  if [ "$total" -eq 0 ]; then verdict=clean
  elif [ $(( c0 + c1 + c2 )) -eq 0 ] && [ "$SKIP_P3" = "1" ]; then verdict=p3-only
  else verdict=dirty
  fi
  other_blocking=""
  if [ "$SKIP_P3" = "1" ]; then
    other_blocking="$bp2"
  else
    if [ -n "$bp2" ] && [ -n "$bp3" ]; then other_blocking="$bp2,$bp3"
    elif [ -n "$bp2" ]; then other_blocking="$bp2"
    else other_blocking="$bp3"
    fi
  fi
  dispute_classes=""
  if [ "$verdict" = "dirty" ]; then
    dispute_classes=$(perl -e '
      my %seen;
      my @all = grep { length && !$seen{$_}++ } map { split /,/ } @ARGV;
      @all = sort { my ($a1)=($a=~/(\d+)/); my ($b1)=($b=~/(\d+)/); ($a1||0) <=> ($b1||0) } @all;
      print join(",", @all);
    ' -- "$bp0" "$bp1" "$other_blocking")
  fi
  risk_acceptable=0; risk_classes=""
  if [ "$verdict" = "dirty" ] && [ "$c0" -eq 0 ] && [ "$c1" -eq 0 ]; then
    risk_classes="$other_blocking"
    [ -n "$risk_classes" ] && risk_acceptable=1
  fi

  # Single-pass rule-file scan + render
  scan_file="$d/rules-scan.tsv"
  rules_4col=""; rules_fp=""; rules_open=0; rbase=$(mget "$d" base_sha)
  : > "$scan_file" || { printf 'VERDICT=error\nREASON=cannot create %s\n' "$scan_file"; exit 5; }
  if [ -n "$rbase" ]; then
    if ! bash "$RULES" scan "$rbase" "$reviewed" > "$scan_file" || ! rules_fp=$(bash "$RULES" fp "$rbase" "$reviewed" --from-scan "$scan_file"); then
      printf 'VERDICT=error\nREASON=rule-file scan failed (review-rules.sh)\nRESULT=%s\n' "$res"
      exit 5
    fi
    rules_4col=$(awk -F '\t' 'NF >= 8 { printf "%s\t%s\t%s\t%s\n", $1, $2, $3, $8 }' "$scan_file")
  fi
  [ -n "$rules_fp" ] && [ "$rules_fp" != "$(sget rules_ack_fp)" ] && rules_open=1
  [ "$rules_open" = 1 ] && case "$verdict" in clean|p3-only) verdict=needs-human ;; esac
  if [ -n "$rbase" ]; then
    if ! bash "$RULES" render "$rbase" "$reviewed" "$rules_fp" "$rules_open" --from-scan "$scan_file" >> "$md"; then
      printf 'VERDICT=error\nREASON=rule-file render failed\nRESULT=%s\n' "$res"
      exit 5
    fi
  fi

  prev_ric=$(snum rounds_in_cycle)
  prev_copen=$(is_cycle_open)
  branch_cycle_counts
  is_cycle_round=1
  [ "$purpose" = "post-rebase-confirmation" ] && is_cycle_round=0
  policy=$(policy_value "$ROUND_TIER")  # of this round, whatever tier is active now
  if [ "$is_cycle_round" -eq 1 ] && continues_ui_light_cycle "$ROUND_TIER"; then
    prev_copen=1
    [ "$C_COMPLETED" -eq 0 ] || C_COMPLETED=$(( C_COMPLETED - 1 ))
  fi
  esc_upgrade_finish=0
  if [ "$purpose" = "confirmation-full" ] && [ "$prev_copen" -eq 0 ] && [ "$(snum clean_streak)" -ge 1 ] && \
     [ "$(sget last_clean_head)" = "$reviewed" ] && [ "$(sget last_clean_base_sha)" = "$rbase" ] && [ "$(sget last_clean_skip_p3)" = "$SKIP_P3" ] && \
     [ "$(sget base_converged_head)" = "$reviewed" ] && [ "$(sget base_converged_base_sha)" = "$rbase" ] && \
     [ "$(sget base_converged_skip_p3)" = "routine-v1:$SKIP_P3" ] && ! routine_enabled; then
    esc_upgrade_finish=1
  fi
  new_c_started="$C_STARTED"
  new_c_completed="$C_COMPLETED"
  new_copen="$prev_copen"
  new_ric="$prev_ric"
  new_dsb=$(snum dirty_since_step_back); new_sbd=$(snum step_backs_done)
  if [ "$is_cycle_round" -eq 1 ]; then
    if [ "$esc_upgrade_finish" -eq 1 ]; then
      if [ "$verdict" = "dirty" ]; then
        new_copen=1
        new_ric=$(( prev_ric + 1 ))
        new_dsb=$(( new_dsb + 1 ))
        if [ "$new_c_completed" -gt 0 ]; then
          new_c_completed=$(( new_c_completed - 1 ))
        fi
      fi
    else
      if [ "$prev_copen" -eq 0 ]; then
        new_c_started=$(( C_STARTED + 1 ))
      fi
      new_copen=1
      new_ric=$(( prev_ric + 1 ))
      if [ "$mode" = "step-back" ]; then
        new_sbd=$(( new_sbd + 1 )); new_dsb=0
      elif [ "$verdict" = "dirty" ]; then
        new_dsb=$(( new_dsb + 1 ))
      fi
    fi
  fi
  new_cycles_used="$new_c_started"
  if [ "$new_c_completed" -gt "$new_cycles_used" ]; then
    new_cycles_used="$new_c_completed"
  fi
  new_rounds_total=$(( $(snum rounds_total) + 1 ))

  new_cs=$(snum clean_streak)
  new_lch=$(sget last_clean_head); new_lcb=$(sget last_clean_base_sha)
  new_lcp=$(sget last_clean_skip_p3); new_lcm=$(sget last_clean_mode)
  new_lcpurp=$(sget last_clean_purpose)
  new_bch=$(sget base_converged_head); new_bcb=$(sget base_converged_base_sha)
  new_bcp=$(sget base_converged_skip_p3); new_bcr=$(sget base_converged_round)
  new_prh=$(sget post_rebase_confirmed_head); new_prb=$(sget post_rebase_confirmed_base_sha); new_prp=$(sget post_rebase_confirmed_skip_p3); new_prr=$(sget post_rebase_confirmed_round)
  rp_fp=""; rp_verdict=""; rp_round=""; rp_head=""; rp_base=""; rp_p3=""; rp_mode=""; rp_purpose=""; rp_tf=""; rp_hm=""; rp_raf=""
  rk_fp=""; rk_round=""; rk_head=""; rk_base=""; rk_p3=""; rk_mode=""; rk_purpose=""; rk_tf=""; rk_hm=""; rk_classes=""; rk_ro=""; rk_rfp=""
  rk_pbch=""; rk_pbcb=""; rk_pbcp=""; rk_pbcr=""
  p1_appeal_eligible=0; p1_appeal_classes=""
  p1a_fp=""; p1a_round=""; p1a_head=""; p1a_base=""; p1a_p3=""; p1a_mode=""; p1a_purpose=""; p1a_tf=""; p1a_hm=""
  p1a_classes=""; p1a_other=""; p1a_ro=""; p1a_rfp=""
  p1a_pbch=""; p1a_pbcb=""; p1a_pbcp=""; p1a_pbcr=""
  disp_fp=""; disp_round=""; disp_head=""; disp_base=""; disp_p3=""; disp_mode=""; disp_purpose=""; disp_tf=""; disp_hm=""
  disp_classes=""; disp_p0=""; disp_p1=""; disp_other=""; disp_ro=""; disp_rfp=""
  disp_pbch=""; disp_pbcb=""; disp_pbcp=""; disp_pbcr=""
  if [ "$verdict" = "dirty" ] && [ "$c0" -eq 0 ] && [ "$c1" -gt 0 ] && [ "$new_ric" -ge 3 ] && [ -n "$bp1" ]; then
    p1_appeal_eligible=1
    p1_appeal_classes="$bp1"
  fi

  case "$verdict" in
    clean|p3-only)
      if [ "$reviewed" = "$new_lch" ] && [ "$rbase" = "$new_lcb" ] && [ "$policy" = "$new_lcp" ]; then
        new_cs=$(( new_cs + 1 ))
      else
        new_cs=1
      fi
      new_lch="$reviewed"; new_lcb="$rbase"; new_lcp="$policy"; new_lcm="$mode"; new_lcpurp="$purpose"
      ;;
    needs-human)
      rp_fp="$rules_fp"; rp_verdict="needs-human"; rp_round="$n"
      rp_head="$reviewed"; rp_base="$rbase"; rp_p3="$policy"; rp_mode="$mode"; rp_purpose="$purpose"
      rp_tf="$cur_tf"; rp_hm="$cur_hm"
      ;;
    dirty)
      if [ "$risk_acceptable" = "1" ] && [ "$purpose" = "post-rebase-confirmation" ]; then
        rk_pbch="$new_bch"; rk_pbcb="$new_bcb"; rk_pbcp="$new_bcp"; rk_pbcr="$new_bcr"
      fi
      if [ "$p1_appeal_eligible" = "1" ] && [ "$purpose" = "post-rebase-confirmation" ]; then
        p1a_pbch="$new_bch"; p1a_pbcb="$new_bcb"; p1a_pbcp="$new_bcp"; p1a_pbcr="$new_bcr"
      fi
      if [ -n "$dispute_classes" ] && [ "$purpose" = "post-rebase-confirmation" ]; then
        disp_pbch="$new_bch"; disp_pbcb="$new_bcb"; disp_pbcp="$new_bcp"; disp_pbcr="$new_bcr"
      fi
      new_cs=0; new_lch=""; new_lcb=""; new_lcp=""; new_lcm=""; new_lcpurp=""
      new_bch=""; new_bcb=""; new_bcp=""; new_bcr=""
      new_prh=""; new_prb=""; new_prp=""; new_prr=""
      if [ -n "$dispute_classes" ]; then
        disp_fp=$(compute_risk_fp "dispute:$n" "$dispute_classes" "$reviewed" "$rbase" "$policy")
        disp_round="$n"; disp_head="$reviewed"; disp_base="$rbase"; disp_p3="$policy"
        disp_mode="$mode"; disp_purpose="$purpose"; disp_tf="$cur_tf"; disp_hm="$cur_hm"
        disp_classes="$dispute_classes"; disp_p0="$bp0"; disp_p1="$bp1"; disp_other="$other_blocking"
        disp_ro="$rules_open"; disp_rfp="$rules_fp"
      fi
      if [ "$risk_acceptable" = "1" ]; then
        rk_fp=$(compute_risk_fp "$n" "$risk_classes" "$reviewed" "$rbase" "$policy")
        rk_round="$n"; rk_head="$reviewed"; rk_base="$rbase"; rk_p3="$policy"
        rk_mode="$mode"; rk_purpose="$purpose"; rk_tf="$cur_tf"; rk_hm="$cur_hm"
        rk_classes="$risk_classes"; rk_ro="$rules_open"; rk_rfp="$rules_fp"
      elif [ "$p1_appeal_eligible" = "1" ]; then
        p1a_fp=$(compute_risk_fp "p1-appeal:$n" "$p1_appeal_classes" "$reviewed" "$rbase" "$policy")
        p1a_round="$n"; p1a_head="$reviewed"; p1a_base="$rbase"; p1a_p3="$policy"
        p1a_mode="$mode"; p1a_purpose="$purpose"; p1a_tf="$cur_tf"; p1a_hm="$cur_hm"
        p1a_classes="$p1_appeal_classes"; p1a_other="$other_blocking"; p1a_ro="$rules_open"; p1a_rfp="$rules_fp"
      fi
      ;;
  esac

  cur_ar="$ACTIVE_ROUND"; new_ar="$cur_ar"
  [ "$cur_ar" = "$d" ] && new_ar=""
  new_next_id=$(snum next_class_id); is_uint "$nxt" && new_next_id="$nxt"

  # Prepare updated active_round.json marking status=finished
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($af, $out, $v, $pr) = @ARGV;
    my $J = JSON::PP->new->utf8;
    open(my $fh, "<:raw", $af) or die "cannot read $af\n"; local $/; my $obj = $J->decode(<$fh>); close $fh;
    $obj->{status} = "finished";
    $obj->{verdict} = $v;
    $obj->{partialApproved} = $pr if length $pr;
    $obj->{mergedSha256} = $ARGV[4];
    $obj->{dismissedSha256} = $ARGV[5] if length $ARGV[5];
    $obj->{observeScope} = $ARGV[6];
    $obj->{closedMs} = int($ARGV[7]) if length($ARGV[6]) && length($ARGV[7]);
    $obj->{reclassified} = $J->decode($ARGV[8]) if length $ARGV[8];
    open(my $oh, ">:raw", $out) or die "cannot write $out\n";
    print $oh $J->pretty->canonical->encode($obj);
    close $oh or die "cannot close $out\n";
  ' -- "$af" "$tx_dir/active_round.json" "$verdict" "$partial_reason" "$snap_merged_sha" "$snap_dism_sha" \
    "$(cr_receipt_scope)" "$(cr_receipt_time_ms)" "$reclassified" || die "cannot prepare tx active_round.json"

  {
    cat "$LEDGER"
    printf '\n## Round %s — %s (%s) — %s — %s (P0×%s P1×%s P2×%s P3×%s) — %s\n' \
      "$n" "$mode" "$purpose" "$(git rev-parse --short "$reviewed")" "$verdict" "$c0" "$c1" "$c2" "$c3" "$(now_utc)"
    if [ -n "$slot_chk" ]; then
      printf '  Partial council approved (%s); absent slots: %s\n' "$partial_reason" "$slot_chk"
    fi
    [ -s "$frag" ] && cat "$frag"
    if [ "$rules_open" = 1 ]; then
      printf '#### Rule-file edits awaiting a person (fingerprint %s)\n' "$rules_fp"
      printf '%s\n' "$rules_4col" | awk -F '\t' '$1 == "needs-human" { printf "- %s %s %s\n", $2, $3, $4 }'
    fi
  } > "$tx_dir/ledger.full" || die "cannot prepare tx ledger"

  recurring=$(compute_recurring "$tx_dir/ledger.full")
  reopen_breached=""
  if [ "$MAX_CLASS_REOPENS" -gt 0 ]; then
    reopen_breached=$(compute_reopen_breached "$tx_dir/ledger.full" "$MAX_CLASS_REOPENS" "$SKIP_P3")
  fi
  sb_trigger_rb=$(mget "$d" trigger_reopen_breached)
  blocking_reopened=$(perl -e '
    use strict; use warnings;
    my ($f, $sp3) = @ARGV;
    open(my $fh, "<:encoding(UTF-8)", $f) or exit 0;
    my @ids;
    while (<$fh>) {
      if (/^### (C\d+)\s+\(reopened\)\s+\[(P[0-3])\]/) {
        next if $sp3 eq "1" && $2 eq "P3";
        push @ids, $1;
      }
    }
    close $fh;
    print join(",", @ids);
  ' -- "$frag" "$SKIP_P3")
  conf_new_p2_only=0
  conf_p2_only=0
  case "$purpose" in
    confirmation-full|post-rebase-confirmation)
      if [ "$verdict" = "dirty" ] && [ "$c0" -eq 0 ] && [ "$c1" -eq 0 ] && [ "$c2" -gt 0 ]; then
        conf_p2_only=1
        if [ -z "$blocking_reopened" ]; then
          conf_new_p2_only=1
        fi
      fi
      ;;
  esac
  risk_prompt_mandatory=0
  if [ "$risk_acceptable" = "1" ] && { [ "$conf_p2_only" = "1" ] || [ "$new_ric" -ge "$RISK_PROMPT_ROUND" ]; }; then
    risk_prompt_mandatory=1
  fi
  rk_mand=""
  if [ "$risk_acceptable" = "1" ]; then
    rk_mand="$risk_prompt_mandatory"
  fi
  stop_required=0; stop_reason=""; underlying_stop_reason=""
  if [ "$verdict" = "dirty" ]; then
    if [ "$MAX_ROUNDS" -gt 0 ] && [ "$new_ric" -ge "$MAX_ROUNDS" ]; then
      stop_required=1; stop_reason=max-rounds-reached
    elif [ "$ROUND_CAP" -gt 0 ] && { [ "$new_dsb" -ge "$ROUND_CAP" ] || [ -n "$reopen_breached" ]; }; then
      if [ "$new_sbd" -ge "$MAX_STEP_BACKS" ]; then
        stop_required=1
        if [ -n "$reopen_breached" ] && [ "$new_dsb" -lt "$ROUND_CAP" ]; then
          stop_reason=class-reopen-exhausted
        else
          stop_reason=step-back-exhausted
        fi
      elif [ "$MAX_ROUNDS" -gt 0 ] && [ "$(( new_ric + 1 ))" -ge "$MAX_ROUNDS" ]; then
        stop_required=1; stop_reason=max-rounds-reached
      fi
    fi
    if [ "$MAX_CYCLES" -gt 0 ]; then
      if [ "$new_cycles_used" -gt "$MAX_CYCLES" ]; then
        if [ "$stop_required" = "1" ] && [ "$stop_reason" != "max-cycles-reached" ]; then
          underlying_stop_reason="$stop_reason"
        fi
        stop_required=1; stop_reason=max-cycles-reached
      elif [ "$stop_required" = "1" ] && [ "$new_cycles_used" -ge "$MAX_CYCLES" ]; then
        underlying_stop_reason="$stop_reason"
        stop_reason=max-cycles-reached
      elif [ "$purpose" = "post-rebase-confirmation" ] && [ "$new_cycles_used" -ge "$MAX_CYCLES" ]; then
        stop_required=1; stop_reason=max-cycles-reached
      fi
    fi
  elif [ "$is_cycle_round" -eq 1 ] && [ "$MAX_CYCLES" -gt 0 ] && [ "$new_cycles_used" -gt "$MAX_CYCLES" ]; then
    stop_required=1; stop_reason=max-cycles-reached
  fi

  cur_diff_lines=$(count_diff_lines "$rbase" "$reviewed")
  prev_bdl=$(sget baseline_diff_lines); prev_bdb=$(sget baseline_diff_base_sha)
  if [ "$new_ric" -eq 1 ] || ! is_uint "$prev_bdl" || [ "$prev_bdb" != "$rbase" ]; then
    base_diff_lines="$cur_diff_lines"
    base_diff_base="$rbase"
  else
    base_diff_lines="$prev_bdl"
    base_diff_base="$prev_bdb"
  fi
  diff_bloat_ratio="1.00"; diff_bloat_warning=0
  if [ "$base_diff_lines" -gt 0 ]; then
    diff_bloat_ratio=$(awk -v c="$cur_diff_lines" -v b="$base_diff_lines" 'BEGIN { printf "%.2f\n", c / b }')
    if [ "$new_ric" -ge 2 ] && [ $(( cur_diff_lines * 2 )) -ge $(( base_diff_lines * 3 )) ] && [ $(( cur_diff_lines - base_diff_lines )) -ge 200 ]; then
      diff_bloat_warning=1
    fi
  fi

  routine_candidates
  if [ "$routine_basis" = local-impact ]; then
    printf '  Local impact and focused checks: %s\n' "$local_impact" >> "$tx_dir/ledger.full" || die "cannot record local impact"
  fi
  build_state_file "$tx_dir/state.full" \
    "routine_basis=$routine_basis" "routine_local_parent=$local_parent" \
    "next_class_id=$new_next_id" \
    "rounds_total=$new_rounds_total" \
    "rounds_in_cycle=$new_ric" \
    "cycle_open=$new_copen" \
    "cycles_started=$new_c_started" \
    "cycles_completed=$new_c_completed" \
    "latest_finished_round=$n" \
    "last_reviewed_head=$reviewed" \
    "last_reviewed_base_sha=$rbase" \
    "last_reviewed_mode=$mode" \
    "last_reviewed_purpose=$purpose" \
    "last_reviewed_verdict=$verdict" \
    "last_reviewed_skip_p3=$policy" \
    "baseline_diff_lines=$base_diff_lines" \
    "baseline_diff_base_sha=$base_diff_base" \
    "dirty_since_step_back=$new_dsb" \
    "step_backs_done=$new_sbd" \
    "reopen_breached=$reopen_breached" \
    "clean_streak=$new_cs" \
    "last_clean_head=$new_lch" \
    "last_clean_base_sha=$new_lcb" \
    "last_clean_skip_p3=$new_lcp" \
    "last_clean_mode=$new_lcm" \
    "last_clean_purpose=$new_lcpurp" \
    "base_converged_head=$new_bch" \
    "base_converged_base_sha=$new_bcb" \
    "base_converged_skip_p3=$new_bcp" \
    "base_converged_round=$new_bcr" \
    "post_rebase_confirmed_head=$new_prh" \
    "post_rebase_confirmed_base_sha=$new_prb" \
    "post_rebase_confirmed_skip_p3=$new_prp" \
    "post_rebase_confirmed_round=$new_prr" \
    "rules_pending_fp=$rp_fp" \
    "rules_pending_verdict=$rp_verdict" \
    "rules_pending_round=$rp_round" \
    "rules_pending_head=$rp_head" \
    "rules_pending_base_sha=$rp_base" \
    "rules_pending_skip_p3=$rp_p3" \
    "rules_pending_mode=$rp_mode" \
    "rules_pending_purpose=$rp_purpose" \
    "rules_pending_tree_fp=$rp_tf" \
    "rules_pending_head_moves=$rp_hm" \
    "rules_pending_risk_accepted_full=$rp_raf" \
    "risk_pending_fp=$rk_fp" \
    "risk_pending_round=$rk_round" \
    "risk_pending_head=$rk_head" \
    "risk_pending_base_sha=$rk_base" \
    "risk_pending_skip_p3=$rk_p3" \
    "risk_pending_mode=$rk_mode" \
    "risk_pending_purpose=$rk_purpose" \
    "risk_pending_mandatory=$rk_mand" \
    "risk_pending_tree_fp=$rk_tf" \
    "risk_pending_head_moves=$rk_hm" \
    "risk_pending_classes=$rk_classes" \
    "risk_pending_rules_open=$rk_ro" \
    "risk_pending_rules_fp=$rk_rfp" \
    "risk_pending_prev_bch=$rk_pbch" \
    "risk_pending_prev_bcb=$rk_pbcb" \
    "risk_pending_prev_bcp=$rk_pbcp" \
    "risk_pending_prev_bcr=$rk_pbcr" \
    "risk_confirm_head=" "risk_confirm_base_sha=" "risk_confirm_skip_p3=" \
    "risk_last_accepted_fp=" "risk_last_accepted_round=" "risk_last_accepted_head=" \
    "risk_last_accepted_base_sha=" "risk_last_accepted_skip_p3=" "risk_last_accepted_tree_fp=" \
    "risk_last_accepted_head_moves=" "risk_last_accepted_classes=" "risk_last_accepted_remaining=" \
    "risk_last_accepted_all=" "risk_last_accepted_next_action=" "risk_last_accepted_next_fp=" \
    "risk_last_accepted_clean_streak=" "risk_last_accepted_rules_fp=" "risk_last_accepted_scope_boundary=" "risk_last_accepted_autonomous_session=" \
    "p1_appeal_pending_fp=$p1a_fp" \
    "p1_appeal_pending_round=$p1a_round" \
    "p1_appeal_pending_head=$p1a_head" \
    "p1_appeal_pending_base_sha=$p1a_base" \
    "p1_appeal_pending_skip_p3=$p1a_p3" \
    "p1_appeal_pending_mode=$p1a_mode" \
    "p1_appeal_pending_purpose=$p1a_purpose" \
    "p1_appeal_pending_tree_fp=$p1a_tf" \
    "p1_appeal_pending_head_moves=$p1a_hm" \
    "p1_appeal_pending_classes=$p1a_classes" \
    "p1_appeal_pending_other_classes=$p1a_other" \
    "p1_appeal_pending_rules_open=$p1a_ro" \
    "p1_appeal_pending_rules_fp=$p1a_rfp" \
    "p1_appeal_pending_prev_bch=$p1a_pbch" \
    "p1_appeal_pending_prev_bcb=$p1a_pbcb" \
    "p1_appeal_pending_prev_bcp=$p1a_pbcp" \
    "p1_appeal_pending_prev_bcr=$p1a_pbcr" \
    "p1_appeal_last_fp=" "p1_appeal_last_round=" "p1_appeal_last_head=" \
    "p1_appeal_last_base_sha=" "p1_appeal_last_skip_p3=" "p1_appeal_last_tree_fp=" \
    "p1_appeal_last_head_moves=" "p1_appeal_last_classes=" "p1_appeal_last_remaining=" \
    "p1_appeal_last_all=" "p1_appeal_last_next_action=" "p1_appeal_last_next_fp=" \
    "p1_appeal_last_risk_fp=" "p1_appeal_last_risk_classes=" "p1_appeal_last_autonomous_session=" \
    "dispute_pending_fp=$disp_fp" \
    "dispute_pending_round=$disp_round" \
    "dispute_pending_head=$disp_head" \
    "dispute_pending_base_sha=$disp_base" \
    "dispute_pending_skip_p3=$disp_p3" \
    "dispute_pending_mode=$disp_mode" \
    "dispute_pending_purpose=$disp_purpose" \
    "dispute_pending_tree_fp=$disp_tf" \
    "dispute_pending_head_moves=$disp_hm" \
    "dispute_pending_classes=$disp_classes" \
    "dispute_pending_p0=$disp_p0" \
    "dispute_pending_p1=$disp_p1" \
    "dispute_pending_other=$disp_other" \
    "dispute_pending_rules_open=$disp_ro" \
    "dispute_pending_rules_fp=$disp_rfp" \
    "dispute_pending_prev_bch=$disp_pbch" \
    "dispute_pending_prev_bcb=$disp_pbcb" \
    "dispute_pending_prev_bcp=$disp_pbcp" \
    "dispute_pending_prev_bcr=$disp_pbcr" \
    "standing_replays=" \
    "active_round_dir=$new_ar"

  shown_cs="$new_cs"; policy_matches "$new_lcp" || shown_cs=0
  {
    printf 'VERDICT=%s\nPURPOSE=%s\nMODE=%s\nROUND=%s\nP0=%s\nP1=%s\nP2=%s\nP3=%s\n' \
      "$verdict" "$purpose" "$mode" "$n" "$c0" "$c1" "$c2" "$c3"
    [ -z "$reclassified" ] || printf 'RECLASSIFIED=%s\n' "$reclassified"
    if [ -n "$routine_basis" ]; then printf 'ROUTINE_BASIS=%s\n' "$routine_basis"; fi
    printf 'NEW_CLASSES=%s\nREOPENED=%s\nRECURRING=%s\nREOPEN_BREACHED=%s\nSTEP_BACK_REOPEN_BREACHED=%s\n' \
      "$new" "$reo" "$recurring" "$reopen_breached" "$sb_trigger_rb"
    printf 'RISK_ACCEPTABLE=%s\nRISK_CLASSES=%s\nRISK_FP=%s\nCONFIRMATION_NEW_P2_ONLY=%s\nRISK_PROMPT_MANDATORY=%s\n' \
      "$risk_acceptable" "$risk_classes" "$rk_fp" "$conf_new_p2_only" "$risk_prompt_mandatory"
    printf 'P1_APPEAL_ELIGIBLE=%s\nP1_APPEAL_CLASSES=%s\nP1_APPEAL_FP=%s\n' \
      "$p1_appeal_eligible" "$p1_appeal_classes" "$p1a_fp"
    printf 'DISPUTE_FP=%s\nDISPUTE_CLASSES=%s\n' "$disp_fp" "$disp_classes"
    printf 'BASELINE_DIFF_LINES=%s\nCURRENT_DIFF_LINES=%s\nDIFF_BLOAT_RATIO=%s\nDIFF_BLOAT_WARNING=%s\n' \
      "$base_diff_lines" "$cur_diff_lines" "$diff_bloat_ratio" "$diff_bloat_warning"
    printf 'STOP_REQUIRED=%s\nSTOP_REASON=%s\n' "$stop_required" "$stop_reason"
    [ -n "$underlying_stop_reason" ] && printf 'UNDERLYING_STOP_REASON=%s\n' "$underlying_stop_reason"
    printf 'ROUNDS_IN_CYCLE=%s/%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\nDIRTY_SINCE_STEP_BACK=%s/%s\nSTEP_BACKS_DONE=%s/%s\nCLEAN_STREAK=%s\n' \
      "$new_ric" "$MAX_ROUNDS" "$new_cycles_used" "$MAX_CYCLES" "$new_c_started" "$new_c_completed" "$new_dsb" "$ROUND_CAP" "$new_sbd" "$MAX_STEP_BACKS" "$shown_cs"
    printf 'REVIEWED_HEAD=%s\nBASE_SHA=%s\nRESULT=%s\nRESULT_JSON=%s\nLEDGER=%s\n' \
      "$reviewed" "$rbase" "$d/review.md" "$res" "$LEDGER"
    if [ -n "$slot_chk" ]; then printf 'ABSENT_SLOTS=%s\n' "$slot_chk"; fi
    printf 'RULE_CHANGES=%s\nRULES_NEED_HUMAN=%s\nRULES_FP=%s\n' \
      "$(printf '%s' "$rules_4col" | grep -c .)" \
      "$( [ "$rules_open" = 1 ] && printf '%s' "$rules_4col" | grep -c '^needs-human' || printf '0')" \
      "$rules_fp"
    if [ -n "$rules_4col" ]; then
      printf '%s\n' "$rules_4col" | awk -F '\t' '{ printf "RULE| [%s] %s %s %s\n", $1, $2, $3, $4 }'
    fi
  } > "$tx_dir/verdict.out" || die "cannot prepare tx verdict"

  commit_tx "$tx_dir" finish "$d"
  cat "$d/verdict"
}

cmd_ack_rules() {
  resolve_paths; ensure_state
  fp="${1:-}"; [ $# -gt 0 ] && shift
  base_arg=""; auto_sess_arg=""; auto_sess_passed=0; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --base) [ $# -ge 2 ] || die "ack-rules: --base requires a value"; base_arg="$2"; shift 2 ;;
      --autonomous-session) [ $# -ge 2 ] || die "ack-rules: --autonomous-session requires a session id"; auto_sess_arg="$2"; auto_sess_passed=1; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) break ;;
    esac
  done
  resolve_knobs "$ign_arg"
  auto_sess_clean=""
  if [ "$auto_sess_passed" -eq 1 ]; then
    auto_sess_clean=$(printf '%s' "$auto_sess_arg" | tr -d '\r\n')
    perl -e 'exit($ARGV[0] =~ /\A[A-Za-z0-9][A-Za-z0-9._:-]{3,79}\z/ && $ARGV[0] !~ /\.\./ ? 0 : 1)' -- "$auto_sess_clean" \
      || die "ack-rules: invalid --autonomous-session id '$auto_sess_clean'"
  fi
  [ -z "$STANDING_ACTOR" ] || set -- ${STANDING_NOTE_TEXT:+"$STANDING_NOTE_TEXT"}
  pending=$(sget rules_pending_fp); pverdict=$(sget rules_pending_verdict)
  [ -n "$pending" ] && [ "$pverdict" = "needs-human" ] || die "ack-rules: no needs-human rule-file edits awaiting a person"
  [ "$fp" = "$pending" ] || die "ack-rules: fingerprint '$fp' does not match pending ($pending)"
  pround=$(sget rules_pending_round); lfr=$(snum latest_finished_round)
  [ "$pround" = "$lfr" ] || die "ack-rules: pending rule approval (round $pround) superseded by round $lfr"

  phead=$(sget rules_pending_head); pbase=$(sget rules_pending_base_sha)
  pp3=$(sget rules_pending_skip_p3); pmode=$(sget rules_pending_mode)
  ppurpose=$(sget rules_pending_purpose)
  ptf=$(sget rules_pending_tree_fp); phm=$(sget rules_pending_head_moves)
  bind_standing_round "$pround" "$phead" "$pbase" "${pp3##*:}" "$phm" "$ptf"

  head=$(git rev-parse HEAD) || die "ack-rules: cannot resolve HEAD"
  [ "$head" = "$phead" ] || die "ack-rules: HEAD mismatch"
  policy_matches "$pp3" || die "ack-rules: $POLICY_ERR"
  if [ -n "$base_arg" ]; then
    bsha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "ack-rules: --base '$base_arg' does not resolve"
    [ "$bsha" = "$pbase" ] || die "ack-rules: base mismatch"
  fi
  if [ -n "$phm" ]; then
    cur_hm=$(head_moves) || die "ack-rules: cannot read HEAD reflog"
    [ "$cur_hm" = "$phm" ] || die "ack-rules: HEAD moved and returned since pending round"
  fi
  if [ -n "$ptf" ]; then
    cur_tf=$(tree_fp_v2) || die "ack-rules: cannot snapshot working tree"
    [ "$cur_tf" = "$ptf" ] || die "ack-rules: working tree changed since pending round"
  fi

  cur_cs=$(snum clean_streak)
  praf=$(sget rules_pending_risk_accepted_full)
  if [ "$praf" = "1" ] && [ "$pmode" = "full" ]; then
    new_cs=2
  elif [ "$phead" = "$(sget last_clean_head)" ] && [ "$pbase" = "$(sget last_clean_base_sha)" ] && [ "$pp3" = "$(sget last_clean_skip_p3)" ]; then
    new_cs=$(( cur_cs + 1 ))
  else
    new_cs=1
  fi

  tx_dir="$STATE_DIR/tx-ack.$$"
  mkdir -p "$tx_dir" || die "cannot create $tx_dir"
  ack_actor="approved by a person (fingerprint $fp)"
  [ -n "$auto_sess_clean" ] && ack_actor="approved (autonomous-mode session $auto_sess_clean; fingerprint $fp)"
  [ -n "$STANDING_ACTOR" ] && ack_actor="approved by $STANDING_ACTOR (fingerprint $fp)"
  {
    cat "$LEDGER" &&
    printf -- '- note %s @%s: rule-file edits %s%s\n' \
      "$(now_utc)" "$(git rev-parse --short HEAD)" "$ack_actor" "${*:+ — $*}"
  } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare ack ledger"; }

  rc_h=""; rc_b=""; rc_p=""
  if [ "$new_cs" -eq 1 ] && [ "$pmode" = "incremental" ] && [ "$(sget risk_last_accepted_round)" = "$pround" ]; then
    rc_h="$phead"; rc_b="$pbase"; rc_p="$pp3"
  fi

  build_state_file "$tx_dir/state.full" \
    "rules_ack_fp=$fp" \
    "rules_pending_fp=" "rules_pending_verdict=" "rules_pending_round=" \
    "rules_pending_head=" "rules_pending_base_sha=" "rules_pending_skip_p3=" \
    "rules_pending_mode=" "rules_pending_purpose=" "rules_pending_tree_fp=" "rules_pending_head_moves=" \
    "rules_pending_risk_accepted_full=" \
    "risk_confirm_head=$rc_h" "risk_confirm_base_sha=$rc_b" "risk_confirm_skip_p3=$rc_p" \
    "clean_streak=$new_cs" \
    "last_clean_head=$phead" "last_clean_base_sha=$pbase" \
    "last_clean_skip_p3=$pp3" "last_clean_mode=$pmode" "last_clean_purpose=$ppurpose"

  commit_tx "$tx_dir" ack-rules
  rm -rf "$tx_dir"
  printf 'ACKED=%s\nCLEAN_STREAK=%s\n' "$fp" "$new_cs"
  [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
  return 0
}

cmd_downgrade_p1() {
  resolve_paths; ensure_state
  fp_arg="${1:-}"
  case "$fp_arg" in
    ''|-*) die "downgrade-p1: P1_APPEAL_FP positional argument is required before flags" ;;
    *) shift ;;
  esac
  all_flag=0; classes_arg=""; base_arg=""; reason_arg=""; auto_sess_arg=""; auto_sess_passed=0; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --all) all_flag=1; shift ;;
      --classes) [ $# -ge 2 ] || die "downgrade-p1: --classes requires a comma-separated list"; classes_arg="$2"; shift 2 ;;
      --base) [ $# -ge 2 ] || die "downgrade-p1: --base requires a value"; base_arg="$2"; shift 2 ;;
      --reason) [ $# -ge 2 ] || die "downgrade-p1: --reason requires a value"; reason_arg="$2"; shift 2 ;;
      --autonomous-session) [ $# -ge 2 ] || die "downgrade-p1: --autonomous-session requires a session id"; auto_sess_arg="$2"; auto_sess_passed=1; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "downgrade-p1: unknown arg '$1'" ;;
    esac
  done
  resolve_knobs "$ign_arg"
  if [ "$all_flag" -eq 1 ] && [ -n "$classes_arg" ]; then
    die "downgrade-p1: pass either --all or --classes, not both"
  fi
  if [ "$all_flag" -eq 0 ] && [ -z "$classes_arg" ]; then
    die "downgrade-p1: --all or --classes C1,C2 is required"
  fi
  reason_clean=$(printf '%s' "$reason_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
  [ -n "$reason_clean" ] || die "downgrade-p1: non-empty --reason (code evidence & confirmation) is required"
  auto_sess_clean=""
  if [ "$auto_sess_passed" -eq 1 ]; then
    auto_sess_clean=$(printf '%s' "$auto_sess_arg" | tr -d '\r\n')
    perl -e 'exit($ARGV[0] =~ /\A[A-Za-z0-9][A-Za-z0-9._:-]{3,79}\z/ && $ARGV[0] !~ /\.\./ ? 0 : 1)' -- "$auto_sess_clean" \
      || die "downgrade-p1: invalid --autonomous-session id '$auto_sess_clean'"
  fi

  [ -z "$ROUND_BLOCKER" ] || die "downgrade-p1: $ROUND_BLOCKER"

  head=$(git rev-parse HEAD) || die "downgrade-p1: cannot resolve HEAD"
  lfr=$(snum latest_finished_round)

  # Idempotent replay after pending.tx recovery or retried identical call
  la_fp=$(sget p1_appeal_last_fp)
  # Standing calls replay only through standing_replays, which names their audit.
  if [ -z "$STANDING_ACTOR" ] && [ -n "$la_fp" ] && [ "$fp_arg" = "$la_fp" ] && [ "$(sget p1_appeal_last_round)" = "$lfr" ]; then
    la_head=$(sget p1_appeal_last_head); la_base=$(sget p1_appeal_last_base_sha)
    la_p3=$(sget p1_appeal_last_skip_p3); la_tf=$(sget p1_appeal_last_tree_fp); la_hm=$(sget p1_appeal_last_head_moves)
    [ "$head" = "$la_head" ] || die "downgrade-p1: replay HEAD mismatch"
    policy_matches "$la_p3" || die "downgrade-p1: replay $POLICY_ERR"
    if [ -n "$base_arg" ]; then
      bsha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "downgrade-p1: --base '$base_arg' does not resolve"
      [ "$bsha" = "$la_base" ] || die "downgrade-p1: replay base mismatch"
    fi
    if [ -n "$la_hm" ]; then
      cur_hm=$(head_moves) || die "downgrade-p1: cannot read HEAD reflog"
      [ "$cur_hm" = "$la_hm" ] || die "downgrade-p1: HEAD moved since downgraded round"
    fi
    if [ -n "$la_tf" ]; then
      cur_tf=$(tree_fp_v2) || die "downgrade-p1: cannot snapshot working tree"
      [ "$cur_tf" = "$la_tf" ] || die "downgrade-p1: working tree changed since downgraded round"
    fi
    la_all=$(sget p1_appeal_last_all); la_cls=$(sget p1_appeal_last_classes)
    if [ "$all_flag" -eq 1 ]; then
      [ "$la_all" = "1" ] || die "downgrade-p1: replay mismatch (previous call for $fp_arg was not --all)"
    else
      norm_req=$(printf '%s' "$classes_arg" | tr -d '[:space:]')
      [ "$norm_req" = "$la_cls" ] || die "downgrade-p1: replay mismatch (previous call downgraded '$la_cls', not '$norm_req')"
    fi
    la_rem=$(sget p1_appeal_last_remaining); la_act=$(sget p1_appeal_last_next_action)
    la_nfp=$(sget p1_appeal_last_next_fp); la_rfp=$(sget p1_appeal_last_risk_fp); la_rcls=$(sget p1_appeal_last_risk_classes)
    la_as=$(sget p1_appeal_last_autonomous_session)
    [ "$auto_sess_clean" = "$la_as" ] || die "downgrade-p1: replay mismatch (--autonomous-session differs from previous call)"
    printf 'IDEMPOTENT_REPLAY=1\nDOWNGRADED_P1=%s\nREMAINING_P1_CLASSES=%s\n' "$la_cls" "$la_rem"
    [ -n "$la_as" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$la_as"
    if [ -n "$la_nfp" ]; then
      printf 'NEXT_P1_APPEAL_FP=%s\nRISK_ACCEPTABLE=0\n' "$la_nfp"
    else
      printf 'RISK_ACCEPTABLE=1\nRISK_CLASSES=%s\nRISK_FP=%s\n' "$la_rcls" "$la_rfp"
    fi
    printf 'NEXT_ACTION=%s\n' "$la_act"
    return 0
  fi

  pfp_pending=$(sget p1_appeal_pending_fp); pround=$(sget p1_appeal_pending_round); pclasses=$(sget p1_appeal_pending_classes)
  [ -n "$pfp_pending" ] && [ -n "$pround" ] && [ -n "$pclasses" ] || die "downgrade-p1: no late-round P0-free P1 findings eligible for downgrade appeal"
  [ "$fp_arg" = "$pfp_pending" ] || die "downgrade-p1: P1_APPEAL_FP '$fp_arg' does not match pending ($pfp_pending)"
  bsha=""
  if [ -n "$base_arg" ]; then
    bsha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "downgrade-p1: --base '$base_arg' does not resolve"
  fi
  validate_p1_appeal_pending_state "$head" "$bsha" || die "downgrade-p1: $P1_APPEAL_VALID_ERR"

  phead=$(sget p1_appeal_pending_head); pbase=$(sget p1_appeal_pending_base_sha)
  pp3=$(sget p1_appeal_pending_skip_p3); pmode=$(sget p1_appeal_pending_mode)
  ppurpose=$(sget p1_appeal_pending_purpose)
  ptf=$(sget p1_appeal_pending_tree_fp); phm=$(sget p1_appeal_pending_head_moves)
  bind_standing_round "$pround" "$phead" "$pbase" "${pp3##*:}" "$phm" "$ptf"
  pother=$(sget p1_appeal_pending_other_classes)
  pro=$(sget p1_appeal_pending_rules_open); prfp=$(sget p1_appeal_pending_rules_fp)
  ppbch=$(sget p1_appeal_pending_prev_bch); ppbcb=$(sget p1_appeal_pending_prev_bcb)
  ppbcp=$(sget p1_appeal_pending_prev_bcp); ppbcr=$(sget p1_appeal_pending_prev_bcr)

  if [ "$all_flag" -eq 1 ]; then
    req_classes="$pclasses"
  else
    req_classes="$classes_arg"
  fi

  split_out=$(perl -e '
    use strict; use warnings;
    my ($allowed_csv, $req_csv, $other_csv, $rnd) = @ARGV;
    my @allowed = grep { length } split /,/, $allowed_csv;
    my %allowed_set = map { $_ => 1 } @allowed;
    my @req = split /,/, $req_csv, -1;
    @req or die "empty --classes\n";
    my (%seen, @down);
    for my $raw (@req) {
      my $c = $raw; $c =~ s/^\s+|\s+$//g;
      $c =~ /\AC[1-9][0-9]*\z/ or die "invalid class id \x27$raw\x27\n";
      die "duplicate class id \x27$c\x27\n" if $seen{$c}++;
      die "class \x27$c\x27 is not an open P1 finding from round $rnd (allowed: $allowed_csv)\n" unless $allowed_set{$c};
      push @down, $c;
    }
    my @rem = grep { !$seen{$_} } @allowed;
    my %comb_seen;
    my @comb = grep { !$comb_seen{$_}++ } (grep { length } split(/,/, $other_csv)), @down;
    @comb = sort { my ($a1)=($a=~/(\d+)/); my ($b1)=($b=~/(\d+)/); $a1 <=> $b1 } @comb;
    print "DOWNGRADED=", join(",", @down), "\n";
    print "REMAINING=", join(",", @rem), "\n";
    print "COMBINED=", join(",", @comb), "\n";
  ' -- "$pclasses" "$req_classes" "$pother" "$pround" 2>&1) || die "downgrade-p1: $split_out"

  downgraded_csv=$(printf '%s\n' "$split_out" | sed -n 's/^DOWNGRADED=//p' | head -n 1)
  remaining_csv=$(printf '%s\n' "$split_out" | sed -n 's/^REMAINING=//p' | head -n 1)
  combined_csv=$(printf '%s\n' "$split_out" | sed -n 's/^COMBINED=//p' | head -n 1)

  tx_dir="$STATE_DIR/tx-p1down.$$"
  mkdir -p "$tx_dir" || die "cannot create $tx_dir"
  p1_actor="confirmed by user"
  [ -n "$auto_sess_clean" ] && p1_actor="autonomous-mode session $auto_sess_clean"
  [ -n "$STANDING_ACTOR" ] && p1_actor="$STANDING_ACTOR"
  {
    cat "$LEDGER" &&
    printf -- '- note %s @%s: p1-downgraded-to-p2 (%s; round %s; fp %s): %s — %s\n' \
      "$(now_utc)" "$(git rev-parse --short HEAD)" "$p1_actor" "$pround" "$fp_arg" "$downgraded_csv" "$reason_clean"
  } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare downgrade-p1 ledger"; }

  if [ -n "$remaining_csv" ]; then
    next_pfp=$(compute_risk_fp "p1-appeal:$pround" "$remaining_csv" "$phead" "$pbase" "$pp3")
    build_state_file "$tx_dir/state.full" \
      "p1_appeal_pending_fp=$next_pfp" \
      "p1_appeal_pending_classes=$remaining_csv" \
      "p1_appeal_pending_other_classes=$combined_csv" \
      "dispute_pending_p1=$remaining_csv" \
      "dispute_pending_other=$combined_csv" \
      "p1_appeal_last_fp=$fp_arg" "p1_appeal_last_round=$pround" \
      "p1_appeal_last_head=$phead" "p1_appeal_last_base_sha=$pbase" \
      "p1_appeal_last_skip_p3=$pp3" "p1_appeal_last_tree_fp=$ptf" \
      "p1_appeal_last_head_moves=$phm" "p1_appeal_last_classes=$downgraded_csv" \
      "p1_appeal_last_remaining=$remaining_csv" "p1_appeal_last_all=$all_flag" \
      "p1_appeal_last_next_action=fix-or-downgrade-remaining-p1" "p1_appeal_last_next_fp=$next_pfp" \
      "p1_appeal_last_risk_fp=" "p1_appeal_last_risk_classes=" \
      "p1_appeal_last_autonomous_session=$auto_sess_clean"
    commit_tx "$tx_dir" downgrade-p1
    rm -rf "$tx_dir"
    printf 'DOWNGRADED_P1=%s\nREMAINING_P1_CLASSES=%s\n' "$downgraded_csv" "$remaining_csv"
    [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
    printf 'NEXT_P1_APPEAL_FP=%s\nRISK_ACCEPTABLE=0\nNEXT_ACTION=fix-or-downgrade-remaining-p1\n' "$next_pfp"
    return 0
  fi

  # All P1s in this round have been explicitly user-downgraded to P2 -> open Step 4r risk_pending_*
  new_rk_fp=$(compute_risk_fp "$pround" "$combined_csv" "$phead" "$pbase" "$pp3")
  build_state_file "$tx_dir/state.full" \
    "p1_appeal_pending_fp=" "p1_appeal_pending_round=" "p1_appeal_pending_head=" "p1_appeal_pending_base_sha=" \
    "p1_appeal_pending_skip_p3=" "p1_appeal_pending_mode=" "p1_appeal_pending_purpose=" \
    "p1_appeal_pending_tree_fp=" "p1_appeal_pending_head_moves=" "p1_appeal_pending_classes=" \
    "p1_appeal_pending_other_classes=" "p1_appeal_pending_rules_open=" "p1_appeal_pending_rules_fp=" \
    "p1_appeal_pending_prev_bch=" "p1_appeal_pending_prev_bcb=" "p1_appeal_pending_prev_bcp=" "p1_appeal_pending_prev_bcr=" \
    "risk_pending_fp=$new_rk_fp" \
    "risk_pending_round=$pround" \
    "risk_pending_head=$phead" \
    "risk_pending_base_sha=$pbase" \
    "risk_pending_skip_p3=$pp3" \
    "risk_pending_mode=$pmode" \
    "risk_pending_purpose=$ppurpose" \
    "risk_pending_mandatory=1" \
    "risk_pending_tree_fp=$ptf" \
    "risk_pending_head_moves=$phm" \
    "risk_pending_classes=$combined_csv" \
    "dispute_pending_p1=" \
    "dispute_pending_other=$combined_csv" \
    "risk_pending_rules_open=$pro" \
    "risk_pending_rules_fp=$prfp" \
    "risk_pending_prev_bch=$ppbch" \
    "risk_pending_prev_bcb=$ppbcb" \
    "risk_pending_prev_bcp=$ppbcp" \
    "risk_pending_prev_bcr=$ppbcr" \
    "risk_last_accepted_fp=" "risk_last_accepted_round=" "risk_last_accepted_head=" \
    "risk_last_accepted_base_sha=" "risk_last_accepted_skip_p3=" "risk_last_accepted_tree_fp=" \
    "risk_last_accepted_head_moves=" "risk_last_accepted_classes=" "risk_last_accepted_remaining=" \
    "risk_last_accepted_all=" "risk_last_accepted_next_action=" "risk_last_accepted_next_fp=" \
    "risk_last_accepted_clean_streak=" "risk_last_accepted_rules_fp=" "risk_last_accepted_scope_boundary=" "risk_last_accepted_autonomous_session=" \
    "p1_appeal_last_fp=$fp_arg" "p1_appeal_last_round=$pround" \
    "p1_appeal_last_head=$phead" "p1_appeal_last_base_sha=$pbase" \
    "p1_appeal_last_skip_p3=$pp3" "p1_appeal_last_tree_fp=$ptf" \
    "p1_appeal_last_head_moves=$phm" "p1_appeal_last_classes=$downgraded_csv" \
    "p1_appeal_last_remaining=" "p1_appeal_last_all=$all_flag" \
    "p1_appeal_last_next_action=accept-risk-4r" "p1_appeal_last_next_fp=" \
    "p1_appeal_last_risk_fp=$new_rk_fp" "p1_appeal_last_risk_classes=$combined_csv" \
    "p1_appeal_last_autonomous_session=$auto_sess_clean"
  commit_tx "$tx_dir" downgrade-p1
  rm -rf "$tx_dir"
  printf 'DOWNGRADED_P1=%s\nREMAINING_P1_CLASSES=\n' "$downgraded_csv"
  [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
  printf 'RISK_ACCEPTABLE=1\nRISK_CLASSES=%s\nRISK_FP=%s\nNEXT_ACTION=accept-risk-4r\n' \
    "$combined_csv" "$new_rk_fp"
}

cmd_accept_risk() {
  resolve_paths; ensure_state
  fp_arg="${1:-}"
  case "$fp_arg" in
    ''|-*) die "accept-risk: RISK_FP positional argument is required before flags" ;;
    *) shift ;;
  esac
  all_flag=0; classes_arg=""; base_arg=""; reason_arg=""; scope_arg=""; scope_passed=0; auto_sess_arg=""; auto_sess_passed=0; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --all) all_flag=1; shift ;;
      --classes) [ $# -ge 2 ] || die "accept-risk: --classes requires a comma-separated list"; classes_arg="$2"; shift 2 ;;
      --base) [ $# -ge 2 ] || die "accept-risk: --base requires a value"; base_arg="$2"; shift 2 ;;
      --reason) [ $# -ge 2 ] || die "accept-risk: --reason requires a value"; reason_arg="$2"; shift 2 ;;
      --scope-boundary) [ $# -ge 2 ] || die "accept-risk: --scope-boundary requires a value"; scope_arg="$2"; scope_passed=1; shift 2 ;;
      --autonomous-session) [ $# -ge 2 ] || die "accept-risk: --autonomous-session requires a session id"; auto_sess_arg="$2"; auto_sess_passed=1; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "accept-risk: unknown arg '$1'" ;;
    esac
  done
  resolve_knobs "$ign_arg"
  if [ "$all_flag" -eq 1 ] && [ -n "$classes_arg" ]; then
    die "accept-risk: pass either --all or --classes, not both"
  fi
  if [ "$all_flag" -eq 0 ] && [ -z "$classes_arg" ]; then
    die "accept-risk: --all or --classes C1,C2 is required"
  fi
  reason_clean=$(printf '%s' "$reason_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
  [ -n "$reason_clean" ] || die "accept-risk: non-empty --reason (business impact & user confirmation) is required"
  scope_clean=""
  if [ "$scope_passed" -eq 1 ]; then
    scope_clean=$(printf '%s' "$scope_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    [ -n "$scope_clean" ] || die "accept-risk: --scope-boundary must be non-empty when provided"
  fi
  auto_sess_clean=""
  if [ "$auto_sess_passed" -eq 1 ]; then
    auto_sess_clean=$(printf '%s' "$auto_sess_arg" | tr -d '\r\n')
    perl -e 'exit($ARGV[0] =~ /\A[A-Za-z0-9][A-Za-z0-9._:-]{3,79}\z/ && $ARGV[0] !~ /\.\./ ? 0 : 1)' -- "$auto_sess_clean" \
      || die "accept-risk: invalid --autonomous-session id '$auto_sess_clean'"
  fi

  [ -z "$ROUND_BLOCKER" ] || die "accept-risk: $ROUND_BLOCKER"

  head=$(git rev-parse HEAD) || die "accept-risk: cannot resolve HEAD"
  lfr=$(snum latest_finished_round)

  # Idempotent replay after pending.tx recovery or retried identical call
  la_fp=$(sget risk_last_accepted_fp)
  # Standing calls replay only through standing_replays, which names their audit.
  if [ -z "$STANDING_ACTOR" ] && [ -n "$la_fp" ] && [ "$fp_arg" = "$la_fp" ] && [ "$(sget risk_last_accepted_round)" = "$lfr" ]; then
    la_head=$(sget risk_last_accepted_head); la_base=$(sget risk_last_accepted_base_sha)
    la_p3=$(sget risk_last_accepted_skip_p3); la_tf=$(sget risk_last_accepted_tree_fp); la_hm=$(sget risk_last_accepted_head_moves)
    [ "$head" = "$la_head" ] || die "accept-risk: replay HEAD mismatch"
    policy_matches "$la_p3" || die "accept-risk: replay $POLICY_ERR"
    if [ -n "$base_arg" ]; then
      bsha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "accept-risk: --base '$base_arg' does not resolve"
      [ "$bsha" = "$la_base" ] || die "accept-risk: replay base mismatch"
    fi
    if [ -n "$la_hm" ]; then
      cur_hm=$(head_moves) || die "accept-risk: cannot read HEAD reflog"
      [ "$cur_hm" = "$la_hm" ] || die "accept-risk: HEAD moved since accepted round"
    fi
    if [ -n "$la_tf" ]; then
      cur_tf=$(tree_fp_v2) || die "accept-risk: cannot snapshot working tree"
      [ "$cur_tf" = "$la_tf" ] || die "accept-risk: working tree changed since accepted round"
    fi
    la_all=$(sget risk_last_accepted_all); la_cls=$(sget risk_last_accepted_classes)
    if [ "$all_flag" -eq 1 ]; then
      [ "$la_all" = "1" ] || die "accept-risk: replay mismatch (previous call for $fp_arg was not --all)"
    else
      norm_req=$(printf '%s' "$classes_arg" | tr -d '[:space:]')
      [ "$norm_req" = "$la_cls" ] || die "accept-risk: replay mismatch (previous call accepted '$la_cls', not '$norm_req')"
    fi
    la_rem=$(sget risk_last_accepted_remaining); la_act=$(sget risk_last_accepted_next_action)
    la_nfp=$(sget risk_last_accepted_next_fp); la_cs=$(sget risk_last_accepted_clean_streak); la_rfp=$(sget risk_last_accepted_rules_fp)
    la_sb=$(sget risk_last_accepted_scope_boundary)
    [ "$scope_clean" = "$la_sb" ] || die "accept-risk: replay mismatch (--scope-boundary differs from previous call)"
    la_as=$(sget risk_last_accepted_autonomous_session)
    [ "$auto_sess_clean" = "$la_as" ] || die "accept-risk: replay mismatch (--autonomous-session differs from previous call)"
    printf 'IDEMPOTENT_REPLAY=1\nACCEPTED_RISK=%s\nREMAINING_RISK_CLASSES=%s\n' "$la_cls" "$la_rem"
    [ -n "$la_sb" ] && printf 'SCOPE_BOUNDARY=%s\n' "$la_sb"
    [ -n "$la_as" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$la_as"
    [ -n "$la_nfp" ] && printf 'NEXT_RISK_FP=%s\n' "$la_nfp"
    [ -n "$la_rfp" ] && printf 'RULES_FP=%s\n' "$la_rfp"
    [ -n "$la_cs" ] && printf 'CLEAN_STREAK=%s\n' "$la_cs"
    printf 'NEXT_ACTION=%s\n' "$la_act"
    return 0
  fi

  rfp_pending=$(sget risk_pending_fp); rround=$(sget risk_pending_round); rclasses=$(sget risk_pending_classes)
  [ -n "$rfp_pending" ] && [ -n "$rround" ] && [ -n "$rclasses" ] || die "accept-risk: no P0/P1-free risk-acceptable findings awaiting confirmation"
  [ "$fp_arg" = "$rfp_pending" ] || die "accept-risk: RISK_FP '$fp_arg' does not match pending ($rfp_pending)"
  bsha=""
  if [ -n "$base_arg" ]; then
    bsha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "accept-risk: --base '$base_arg' does not resolve"
  fi
  validate_risk_pending_state "$head" "$bsha" || die "accept-risk: $RISK_VALID_ERR"

  rhead=$(sget risk_pending_head); rbase=$(sget risk_pending_base_sha)
  rp3=$(sget risk_pending_skip_p3); rmode=$(sget risk_pending_mode)
  rpurpose=$(sget risk_pending_purpose)
  rtf=$(sget risk_pending_tree_fp); rhm=$(sget risk_pending_head_moves)
  bind_standing_round "$rround" "$rhead" "$rbase" "${rp3##*:}" "$rhm" "$rtf"
  rro=$(sget risk_pending_rules_open); rrfp=$(sget risk_pending_rules_fp)
  rpbch=$(sget risk_pending_prev_bch); rpbcb=$(sget risk_pending_prev_bcb)
  rpbcp=$(sget risk_pending_prev_bcp); rpbcr=$(sget risk_pending_prev_bcr)

  if [ "$all_flag" -eq 1 ]; then
    req_classes="$rclasses"
  else
    req_classes="$classes_arg"
  fi

  split_out=$(perl -e '
    use strict; use warnings;
    my ($allowed_csv, $req_csv, $rnd) = @ARGV;
    my @allowed = grep { length } split /,/, $allowed_csv;
    my %allowed_set = map { $_ => 1 } @allowed;
    my @req = split /,/, $req_csv, -1;
    @req or die "empty --classes\n";
    my (%seen, @acc);
    for my $raw (@req) {
      my $c = $raw; $c =~ s/^\s+|\s+$//g;
      $c =~ /\AC[1-9][0-9]*\z/ or die "invalid class id \x27$raw\x27\n";
      die "duplicate class id \x27$c\x27\n" if $seen{$c}++;
      die "class \x27$c\x27 is not an open P0/P1-free finding from round $rnd (allowed: $allowed_csv)\n" unless $allowed_set{$c};
      push @acc, $c;
    }
    my @rem = grep { !$seen{$_} } @allowed;
    print "ACCEPTED=", join(",", @acc), "\n";
    print "REMAINING=", join(",", @rem), "\n";
  ' -- "$rclasses" "$req_classes" "$rround" 2>&1) || die "accept-risk: $split_out"

  accepted_csv=$(printf '%s\n' "$split_out" | sed -n 's/^ACCEPTED=//p' | head -n 1)
  remaining_csv=$(printf '%s\n' "$split_out" | sed -n 's/^REMAINING=//p' | head -n 1)

  tx_dir="$STATE_DIR/tx-risk.$$"
  mkdir -p "$tx_dir" || die "cannot create $tx_dir"
  scope_suffix=""
  [ -n "$scope_clean" ] && scope_suffix=" [policy-boundary: $scope_clean]"
  source_tag="confirmed by user"
  [ -n "$auto_sess_clean" ] && source_tag="autonomous-mode session $auto_sess_clean"
  [ -n "$STANDING_ACTOR" ] && source_tag="$STANDING_ACTOR"
  {
    cat "$LEDGER" &&
    printf -- '- note %s @%s: accepted-risk (known risk, %s; round %s; fp %s; scoped to confirmed instances/trigger/impact): %s — %s%s\n' \
      "$(now_utc)" "$(git rev-parse --short HEAD)" "$source_tag" "$rround" "$fp_arg" "$accepted_csv" "$reason_clean" "$scope_suffix"
  } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare accept-risk ledger"; }

  if [ -n "$remaining_csv" ]; then
    next_rfp=$(compute_risk_fp "$rround" "$remaining_csv" "$rhead" "$rbase" "$rp3")
    next_dfp=$(compute_risk_fp "dispute:$rround" "$remaining_csv" "$rhead" "$rbase" "$rp3")
    build_state_file "$tx_dir/state.full" \
      "risk_pending_fp=$next_rfp" \
      "risk_pending_classes=$remaining_csv" \
      "dispute_pending_fp=$next_dfp" \
      "dispute_pending_classes=$remaining_csv" \
      "dispute_pending_other=$remaining_csv" \
      "risk_last_accepted_fp=$fp_arg" "risk_last_accepted_round=$rround" \
      "risk_last_accepted_head=$rhead" "risk_last_accepted_base_sha=$rbase" \
      "risk_last_accepted_skip_p3=$rp3" "risk_last_accepted_tree_fp=$rtf" \
      "risk_last_accepted_head_moves=$rhm" "risk_last_accepted_classes=$accepted_csv" \
      "risk_last_accepted_remaining=$remaining_csv" "risk_last_accepted_all=$all_flag" \
      "risk_last_accepted_next_action=fix-remaining" "risk_last_accepted_next_fp=$next_rfp" \
      "risk_last_accepted_clean_streak=" "risk_last_accepted_rules_fp=" \
      "risk_last_accepted_scope_boundary=$scope_clean" \
      "risk_last_accepted_autonomous_session=$auto_sess_clean"
    commit_tx "$tx_dir" accept-risk
    rm -rf "$tx_dir"
    printf 'ACCEPTED_RISK=%s\nREMAINING_RISK_CLASSES=%s\n' "$accepted_csv" "$remaining_csv"
    [ -n "$scope_clean" ] && printf 'SCOPE_BOUNDARY=%s\n' "$scope_clean"
    [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
    printf 'NEXT_RISK_FP=%s\nNEXT_ACTION=fix-remaining\n' "$next_rfp"
    return 0
  fi

  # All blocking low-ROI findings in this round have been accepted by the user.
  cur_dsb=$(snum dirty_since_step_back)
  new_dsb="$cur_dsb"
  [ "$rpurpose" != "post-rebase-confirmation" ] && [ "$new_dsb" -gt 0 ] && new_dsb=$(( new_dsb - 1 ))

  eff_mode="$rmode"
  [ "$eff_mode" = "step-back" ] && eff_mode="full"

  # Never bypass unapproved rule-file edits (4h needs-human).
  if [ "$rro" = "1" ] && [ -n "$rrfp" ] && [ "$rrfp" != "$(sget rules_ack_fp)" ]; then
    raf=0; [ "$eff_mode" = "full" ] && raf=1
    restore_bch="$(sget base_converged_head)"; restore_bcb="$(sget base_converged_base_sha)"
    restore_bcp="$(sget base_converged_skip_p3)"; restore_bcr="$(sget base_converged_round)"
    if [ "$rpurpose" = "post-rebase-confirmation" ] && [ -n "$rpbch" ]; then
      restore_bch="$rpbch"; restore_bcb="$rpbcb"; restore_bcp="$rpbcp"; restore_bcr="$rpbcr"
    fi
    build_state_file "$tx_dir/state.full" \
      "dirty_since_step_back=$new_dsb" \
      "base_converged_head=$restore_bch" "base_converged_base_sha=$restore_bcb" \
      "base_converged_skip_p3=$restore_bcp" "base_converged_round=$restore_bcr" \
      "risk_pending_fp=" "risk_pending_round=" "risk_pending_head=" "risk_pending_base_sha=" \
      "risk_pending_skip_p3=" "risk_pending_mode=" "risk_pending_purpose=" "risk_pending_mandatory=" \
      "risk_pending_tree_fp=" "risk_pending_head_moves=" "risk_pending_classes=" \
      "risk_pending_rules_open=" "risk_pending_rules_fp=" \
      "risk_pending_prev_bch=" "risk_pending_prev_bcb=" "risk_pending_prev_bcp=" "risk_pending_prev_bcr=" \
      "dispute_pending_fp=" "dispute_pending_round=" "dispute_pending_head=" "dispute_pending_base_sha=" \
      "dispute_pending_skip_p3=" "dispute_pending_mode=" "dispute_pending_purpose=" \
      "dispute_pending_tree_fp=" "dispute_pending_head_moves=" "dispute_pending_classes=" \
      "dispute_pending_p0=" "dispute_pending_p1=" "dispute_pending_other=" \
      "dispute_pending_rules_open=" "dispute_pending_rules_fp=" \
      "dispute_pending_prev_bch=" "dispute_pending_prev_bcb=" "dispute_pending_prev_bcp=" "dispute_pending_prev_bcr=" \
      "risk_confirm_head=" "risk_confirm_base_sha=" "risk_confirm_skip_p3=" \
      "risk_last_accepted_fp=$fp_arg" "risk_last_accepted_round=$rround" \
      "risk_last_accepted_head=$rhead" "risk_last_accepted_base_sha=$rbase" \
      "risk_last_accepted_skip_p3=$rp3" "risk_last_accepted_tree_fp=$rtf" \
      "risk_last_accepted_head_moves=$rhm" "risk_last_accepted_classes=$accepted_csv" \
      "risk_last_accepted_remaining=" "risk_last_accepted_all=$all_flag" \
      "risk_last_accepted_next_action=needs-human" "risk_last_accepted_next_fp=" \
      "risk_last_accepted_clean_streak=" "risk_last_accepted_rules_fp=$rrfp" \
      "risk_last_accepted_scope_boundary=$scope_clean" \
      "risk_last_accepted_autonomous_session=$auto_sess_clean" \
      "rules_pending_fp=$rrfp" "rules_pending_verdict=needs-human" "rules_pending_round=$rround" \
      "rules_pending_head=$rhead" "rules_pending_base_sha=$rbase" "rules_pending_skip_p3=$rp3" \
      "rules_pending_mode=$eff_mode" "rules_pending_purpose=$rpurpose" "rules_pending_tree_fp=$rtf" "rules_pending_head_moves=$rhm" \
      "rules_pending_risk_accepted_full=$raf"
    commit_tx "$tx_dir" accept-risk
    rm -rf "$tx_dir"
    printf 'ACCEPTED_RISK=%s\nREMAINING_RISK_CLASSES=\n' "$accepted_csv"
    [ -n "$scope_clean" ] && printf 'SCOPE_BOUNDARY=%s\n' "$scope_clean"
    [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
    printf 'RULES_FP=%s\nNEXT_ACTION=needs-human\n' "$rrfp"
    return 0
  fi

  rc_h=""; rc_b=""; rc_p=""
  if [ "$eff_mode" = "full" ]; then
    new_cs=2
    next_act="converged"
  else
    new_cs=1
    next_act="confirmation-full"
    rc_h="$rhead"; rc_b="$rbase"; rc_p="$rp3"
  fi
  restore_bch="$(sget base_converged_head)"; restore_bcb="$(sget base_converged_base_sha)"
  restore_bcp="$(sget base_converged_skip_p3)"; restore_bcr="$(sget base_converged_round)"
  if [ "$rpurpose" = "post-rebase-confirmation" ] && [ -n "$rpbch" ]; then
    restore_bch="$rpbch"; restore_bcb="$rpbcb"; restore_bcp="$rpbcp"; restore_bcr="$rpbcr"
  fi

  build_state_file "$tx_dir/state.full" \
    "dirty_since_step_back=$new_dsb" \
    "clean_streak=$new_cs" \
    "last_clean_head=$rhead" "last_clean_base_sha=$rbase" \
    "last_clean_skip_p3=$rp3" "last_clean_mode=$eff_mode" "last_clean_purpose=$rpurpose" \
    "base_converged_head=$restore_bch" "base_converged_base_sha=$restore_bcb" \
    "base_converged_skip_p3=$restore_bcp" "base_converged_round=$restore_bcr" \
    "risk_confirm_head=$rc_h" "risk_confirm_base_sha=$rc_b" "risk_confirm_skip_p3=$rc_p" \
    "risk_pending_fp=" "risk_pending_round=" "risk_pending_head=" "risk_pending_base_sha=" \
    "risk_pending_skip_p3=" "risk_pending_mode=" "risk_pending_purpose=" "risk_pending_mandatory=" \
    "risk_pending_tree_fp=" "risk_pending_head_moves=" "risk_pending_classes=" \
    "risk_pending_rules_open=" "risk_pending_rules_fp=" \
    "risk_pending_prev_bch=" "risk_pending_prev_bcb=" "risk_pending_prev_bcp=" "risk_pending_prev_bcr=" \
    "dispute_pending_fp=" "dispute_pending_round=" "dispute_pending_head=" "dispute_pending_base_sha=" \
    "dispute_pending_skip_p3=" "dispute_pending_mode=" "dispute_pending_purpose=" \
    "dispute_pending_tree_fp=" "dispute_pending_head_moves=" "dispute_pending_classes=" \
    "dispute_pending_p0=" "dispute_pending_p1=" "dispute_pending_other=" \
    "dispute_pending_rules_open=" "dispute_pending_rules_fp=" \
    "dispute_pending_prev_bch=" "dispute_pending_prev_bcb=" "dispute_pending_prev_bcp=" "dispute_pending_prev_bcr=" \
    "risk_last_accepted_fp=$fp_arg" "risk_last_accepted_round=$rround" \
    "risk_last_accepted_head=$rhead" "risk_last_accepted_base_sha=$rbase" \
    "risk_last_accepted_skip_p3=$rp3" "risk_last_accepted_tree_fp=$rtf" \
    "risk_last_accepted_head_moves=$rhm" "risk_last_accepted_classes=$accepted_csv" \
    "risk_last_accepted_remaining=" "risk_last_accepted_all=$all_flag" \
    "risk_last_accepted_next_action=$next_act" "risk_last_accepted_next_fp=" \
    "risk_last_accepted_clean_streak=$new_cs" "risk_last_accepted_rules_fp=" \
    "risk_last_accepted_scope_boundary=$scope_clean" \
    "risk_last_accepted_autonomous_session=$auto_sess_clean"
  commit_tx "$tx_dir" accept-risk
  rm -rf "$tx_dir"
  printf 'ACCEPTED_RISK=%s\nREMAINING_RISK_CLASSES=\n' "$accepted_csv"
  [ -n "$scope_clean" ] && printf 'SCOPE_BOUNDARY=%s\n' "$scope_clean"
  [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
  printf 'CLEAN_STREAK=%s\nNEXT_ACTION=%s\n' "$new_cs" "$next_act"
}

cmd_adjudicate_scope() {
  resolve_paths; ensure_state
  fp_arg="${1:-}"
  case "$fp_arg" in
    ''|-*) die "adjudicate-scope: DISPUTE_FP positional argument is required before flags" ;;
    *) shift ;;
  esac
  classes_arg=""; decision_arg=""; user_confirmed=0; auto_sess_arg=""; auto_sess_passed=0; reason_arg=""; evidence_arg=""
  scope_arg=""; scope_passed=0; base_arg=""; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --classes) [ $# -ge 2 ] || die "adjudicate-scope: --classes requires a comma-separated list"; classes_arg="$2"; shift 2 ;;
      --decision) [ $# -ge 2 ] || die "adjudicate-scope: --decision requires out-of-scope|downgrade-to-risk|must-fix"; decision_arg="$2"; shift 2 ;;
      --user-confirmed) user_confirmed=1; shift ;;
      --autonomous-session) [ $# -ge 2 ] || die "adjudicate-scope: --autonomous-session requires a session id"; auto_sess_arg="$2"; auto_sess_passed=1; shift 2 ;;
      --reason) [ $# -ge 2 ] || die "adjudicate-scope: --reason requires text"; reason_arg="$2"; shift 2 ;;
      --evidence) [ $# -ge 2 ] || die "adjudicate-scope: --evidence requires text"; evidence_arg="$2"; shift 2 ;;
      --scope-boundary) [ $# -ge 2 ] || die "adjudicate-scope: --scope-boundary requires text"; scope_arg="$2"; scope_passed=1; shift 2 ;;
      --base) [ $# -ge 2 ] || die "adjudicate-scope: --base requires a value"; base_arg="$2"; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "adjudicate-scope: unknown arg '$1'" ;;
    esac
  done
  resolve_knobs "$ign_arg"
  if [ "$user_confirmed" -eq 1 ] && [ "$auto_sess_passed" -eq 1 ]; then
    die "adjudicate-scope: pass either --user-confirmed or --autonomous-session, not both"
  fi
  if [ "$user_confirmed" -eq 0 ] && [ "$auto_sess_passed" -eq 0 ] && [ -z "$STANDING_ACTOR" ]; then
    die "adjudicate-scope: --user-confirmed (or --autonomous-session SESSION_ID in opt-in autonomous mode) is mandatory — silent agent self-approval is forbidden"
  fi
  auto_sess_clean=""
  if [ "$auto_sess_passed" -eq 1 ]; then
    auto_sess_clean=$(printf '%s' "$auto_sess_arg" | tr -d '\r\n')
    perl -e 'exit($ARGV[0] =~ /\A[A-Za-z0-9][A-Za-z0-9._:-]{3,79}\z/ && $ARGV[0] !~ /\.\./ ? 0 : 1)' -- "$auto_sess_clean" \
      || die "adjudicate-scope: invalid --autonomous-session id '$auto_sess_clean'"
  fi
  [ -n "$classes_arg" ] || die "adjudicate-scope: --classes C1[,C2] is required"
  case "$decision_arg" in
    out-of-scope|downgrade-to-risk|must-fix) ;;
    *) die "adjudicate-scope: --decision must be out-of-scope, downgrade-to-risk, or must-fix (got '$decision_arg')" ;;
  esac
  reason_clean=$(printf '%s' "$reason_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
  [ -n "$reason_clean" ] || die "adjudicate-scope: non-empty --reason is required"
  evidence_clean=$(printf '%s' "$evidence_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
  [ -n "$evidence_clean" ] || die "adjudicate-scope: non-empty --evidence (code/impact/cost basis) is required"
  scope_clean=""
  if [ "$scope_passed" -eq 1 ]; then
    scope_clean=$(printf '%s' "$scope_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    [ -n "$scope_clean" ] || die "adjudicate-scope: --scope-boundary must be non-empty when provided"
  fi
  if [ "$decision_arg" = "out-of-scope" ] && [ -z "$scope_clean" ]; then
    die "adjudicate-scope: --scope-boundary is required when --decision is out-of-scope"
  fi

  head=$(git rev-parse HEAD) || die "adjudicate-scope: cannot resolve HEAD"
  bsha=""
  if [ -n "$base_arg" ]; then
    bsha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "adjudicate-scope: --base '$base_arg' does not resolve"
  fi
  dfp_pending=$(sget dispute_pending_fp); dround=$(sget dispute_pending_round); dclasses=$(sget dispute_pending_classes)
  [ -n "$dfp_pending" ] && [ -n "$dround" ] && [ -n "$dclasses" ] || die "adjudicate-scope: no open blocking findings awaiting adjudication"
  [ "$fp_arg" = "$dfp_pending" ] || die "adjudicate-scope: DISPUTE_FP '$fp_arg' does not match pending ($dfp_pending)"
  validate_dispute_pending_state "$head" "$bsha" || die "adjudicate-scope: $DISPUTE_VALID_ERR"

  dhead=$(sget dispute_pending_head); dbase=$(sget dispute_pending_base_sha)
  dp3=$(sget dispute_pending_skip_p3); dmode=$(sget dispute_pending_mode)
  dpurpose=$(sget dispute_pending_purpose); dtf=$(sget dispute_pending_tree_fp); dhm=$(sget dispute_pending_head_moves)
  bind_standing_round "$dround" "$dhead" "$dbase" "${dp3##*:}" "$dhm" "$dtf"
  dp0=$(sget dispute_pending_p0); dp1=$(sget dispute_pending_p1); dother=$(sget dispute_pending_other)
  dro=$(sget dispute_pending_rules_open); drfp=$(sget dispute_pending_rules_fp)
  dpbch=$(sget dispute_pending_prev_bch); dpbcb=$(sget dispute_pending_prev_bcb)
  dpbcp=$(sget dispute_pending_prev_bcp); dpbcr=$(sget dispute_pending_prev_bcr)

  split_out=$(perl -e '
    use strict; use warnings;
    my ($allowed_csv, $req_csv, $p0_csv, $p1_csv, $oth_csv, $rnd) = @ARGV;
    my @allowed = grep { length } split /,/, $allowed_csv;
    my %allowed_set = map { $_ => 1 } @allowed;
    my @req = split /,/, $req_csv, -1;
    @req or die "empty --classes\n";
    my (%seen, @adj);
    for my $raw (@req) {
      my $c = $raw; $c =~ s/^\s+|\s+$//g;
      $c =~ /\AC[1-9][0-9]*\z/ or die "invalid class id \x27$raw\x27\n";
      die "duplicate class id \x27$c\x27\n" if $seen{$c}++;
      die "class \x27$c\x27 is not an open blocking finding from round $rnd (allowed: $allowed_csv)\n" unless $allowed_set{$c};
      push @adj, $c;
    }
    my $filter = sub {
      my ($csv) = @_;
      return join(",", grep { length && !$seen{$_} } split(/,/, $csv));
    };
    print "ADJ=", join(",", @adj), "\n";
    print "REM_ALL=", join(",", grep { !$seen{$_} } @allowed), "\n";
    print "REM_P0=", $filter->($p0_csv), "\n";
    print "REM_P1=", $filter->($p1_csv), "\n";
    print "REM_OTH=", $filter->($oth_csv), "\n";
  ' -- "$dclasses" "$classes_arg" "$dp0" "$dp1" "$dother" "$dround" 2>&1) || die "adjudicate-scope: $split_out"

  adj_csv=$(printf '%s\n' "$split_out" | sed -n 's/^ADJ=//p' | head -n 1)
  rem_all=$(printf '%s\n' "$split_out" | sed -n 's/^REM_ALL=//p' | head -n 1)
  rem_p0=$(printf '%s\n' "$split_out" | sed -n 's/^REM_P0=//p' | head -n 1)
  rem_p1=$(printf '%s\n' "$split_out" | sed -n 's/^REM_P1=//p' | head -n 1)
  rem_oth=$(printf '%s\n' "$split_out" | sed -n 's/^REM_OTH=//p' | head -n 1)

  tx_dir="$STATE_DIR/tx-adjudicate.$$"
  mkdir -p "$tx_dir" || die "cannot create $tx_dir"
  short_h=$(git rev-parse --short HEAD)
  ts_now=$(now_utc)
  adj_actor="confirmed by user"
  wl_actor="user-confirmed"
  must_fix_marker="user-confirmed-must-fix"
  if [ -n "$auto_sess_clean" ]; then
    adj_actor="autonomous-mode session $auto_sess_clean"
    wl_actor="autonomous-mode session $auto_sess_clean"
  fi
  if [ -n "$STANDING_ACTOR" ]; then
    adj_actor="$STANDING_ACTOR"; wl_actor="$STANDING_ACTOR"; must_fix_marker="standing-must-fix"
  fi

  if [ "$decision_arg" = "must-fix" ]; then
    {
      cat "$LEDGER" &&
      printf -- '- note %s @%s: %s (%s; round %s; fp %s): %s — reason: %s | evidence: %s\n' \
        "$ts_now" "$short_h" "$must_fix_marker" "$adj_actor" "$dround" "$fp_arg" "$adj_csv" "$reason_clean" "$evidence_clean"
    } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare adjudicate-scope ledger"; }
    build_state_file "$tx_dir/state.full"
    commit_tx "$tx_dir" adjudicate-scope
    rm -rf "$tx_dir"
    printf 'ADJUDICATED_CLASSES=%s\nDECISION=must-fix\nREMAINING_BLOCKING_CLASSES=%s\nDISPUTE_FP=%s\n' \
      "$adj_csv" "$dclasses" "$fp_arg"
    [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
    printf 'NEXT_ACTION=fix-must-fix\n'
    return 0
  fi

  wl_updated=0
  if [ "$decision_arg" = "out-of-scope" ]; then
    {
      cat "$LEDGER" &&
      printf -- '- note %s @%s: scope-excluded (%s; round %s; fp %s): %s — boundary: %s | reason: %s | evidence: %s\n' \
        "$ts_now" "$short_h" "$adj_actor" "$dround" "$fp_arg" "$adj_csv" "$scope_clean" "$reason_clean" "$evidence_clean"
    } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare adjudicate-scope ledger"; }
    wl_path="$STATE_DIR/scope-whitelist.md"
    [ ! -L "$wl_path" ] && [ ! -d "$wl_path" ] || { rm -rf "$tx_dir"; die "adjudicate-scope: refusing symlink or directory at $wl_path"; }
    {
      [ -f "$wl_path" ] && cat "$wl_path"
      printf -- '- [%s @round %s] %s (%s: %s)\n' "$adj_csv" "$dround" "$scope_clean" "$wl_actor" "$reason_clean"
    } > "$tx_dir/scope-whitelist.full" || { rm -rf "$tx_dir"; die "cannot prepare scope-whitelist.md"; }
    wl_updated=1
  else
    scope_suffix=""
    [ -n "$scope_clean" ] && scope_suffix=" [policy-boundary: $scope_clean]"
    {
      cat "$LEDGER" &&
      printf -- '- note %s @%s: accepted-risk (known risk, %s via scope/severity adjudication; round %s; fp %s; scoped to confirmed instances/trigger/impact): %s — reason: %s | evidence: %s%s\n' \
        "$ts_now" "$short_h" "$adj_actor" "$dround" "$fp_arg" "$adj_csv" "$reason_clean" "$evidence_clean" "$scope_suffix"
    } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare adjudicate-scope ledger"; }
  fi

  if [ -n "$rem_all" ]; then
    next_dfp=$(compute_risk_fp "dispute:$dround" "$rem_all" "$dhead" "$dbase" "$dp3")
    nrk_fp=""; nrk_round=""; nrk_head=""; nrk_base=""; nrk_p3=""; nrk_mode=""; nrk_purpose=""; nrk_mand=""; nrk_tf=""; nrk_hm=""
    nrk_classes=""; nrk_ro=""; nrk_rfp=""; nrk_pbch=""; nrk_pbcb=""; nrk_pbcp=""; nrk_pbcr=""
    np1_fp=""; np1_round=""; np1_head=""; np1_base=""; np1_p3=""; np1_mode=""; np1_purpose=""; np1_tf=""; np1_hm=""
    np1_classes=""; np1_other=""; np1_ro=""; np1_rfp=""; np1_pbch=""; np1_pbcb=""; np1_pbcp=""; np1_pbcr=""
    cur_ric=$(snum rounds_in_cycle)
    if [ -z "$rem_p0" ] && [ -z "$rem_p1" ] && [ -n "$rem_oth" ]; then
      nrk_fp=$(compute_risk_fp "$dround" "$rem_oth" "$dhead" "$dbase" "$dp3")
      nrk_round="$dround"; nrk_head="$dhead"; nrk_base="$dbase"; nrk_p3="$dp3"
      nrk_mode="$dmode"; nrk_purpose="$dpurpose"; nrk_tf="$dtf"; nrk_hm="$dhm"
      nrk_classes="$rem_oth"; nrk_ro="$dro"; nrk_rfp="$drfp"
      nrk_pbch="$dpbch"; nrk_pbcb="$dpbcb"; nrk_pbcp="$dpbcp"; nrk_pbcr="$dpbcr"
      nrk_mand=0
      if [ "$cur_ric" -ge "$RISK_PROMPT_ROUND" ] || [ "$dpurpose" = "confirmation-full" ] || [ "$dpurpose" = "post-rebase-confirmation" ]; then
        nrk_mand=1
      fi
    elif [ -z "$rem_p0" ] && [ -n "$rem_p1" ] && [ "$cur_ric" -ge 3 ]; then
      np1_fp=$(compute_risk_fp "p1-appeal:$dround" "$rem_p1" "$dhead" "$dbase" "$dp3")
      np1_round="$dround"; np1_head="$dhead"; np1_base="$dbase"; np1_p3="$dp3"
      np1_mode="$dmode"; np1_purpose="$dpurpose"; np1_tf="$dtf"; np1_hm="$dhm"
      np1_classes="$rem_p1"; np1_other="$rem_oth"; np1_ro="$dro"; np1_rfp="$drfp"
      np1_pbch="$dpbch"; np1_pbcb="$dpbcb"; np1_pbcp="$dpbcp"; np1_pbcr="$dpbcr"
    fi
    build_state_file "$tx_dir/state.full" \
      "dispute_pending_fp=$next_dfp" \
      "dispute_pending_classes=$rem_all" \
      "dispute_pending_p0=$rem_p0" \
      "dispute_pending_p1=$rem_p1" \
      "dispute_pending_other=$rem_oth" \
      "risk_pending_fp=$nrk_fp" "risk_pending_round=$nrk_round" "risk_pending_head=$nrk_head" "risk_pending_base_sha=$nrk_base" \
      "risk_pending_skip_p3=$nrk_p3" "risk_pending_mode=$nrk_mode" "risk_pending_purpose=$nrk_purpose" "risk_pending_mandatory=$nrk_mand" \
      "risk_pending_tree_fp=$nrk_tf" "risk_pending_head_moves=$nrk_hm" "risk_pending_classes=$nrk_classes" \
      "risk_pending_rules_open=$nrk_ro" "risk_pending_rules_fp=$nrk_rfp" \
      "risk_pending_prev_bch=$nrk_pbch" "risk_pending_prev_bcb=$nrk_pbcb" "risk_pending_prev_bcp=$nrk_pbcp" "risk_pending_prev_bcr=$nrk_pbcr" \
      "p1_appeal_pending_fp=$np1_fp" "p1_appeal_pending_round=$np1_round" "p1_appeal_pending_head=$np1_head" "p1_appeal_pending_base_sha=$np1_base" \
      "p1_appeal_pending_skip_p3=$np1_p3" "p1_appeal_pending_mode=$np1_mode" "p1_appeal_pending_purpose=$np1_purpose" \
      "p1_appeal_pending_tree_fp=$np1_tf" "p1_appeal_pending_head_moves=$np1_hm" "p1_appeal_pending_classes=$np1_classes" \
      "p1_appeal_pending_other_classes=$np1_other" "p1_appeal_pending_rules_open=$np1_ro" "p1_appeal_pending_rules_fp=$np1_rfp" \
      "p1_appeal_pending_prev_bch=$np1_pbch" "p1_appeal_pending_prev_bcb=$np1_pbcb" "p1_appeal_pending_prev_bcp=$np1_pbcp" "p1_appeal_pending_prev_bcr=$np1_pbcr"
    commit_tx "$tx_dir" adjudicate-scope
    rm -rf "$tx_dir"
    printf 'ADJUDICATED_CLASSES=%s\nDECISION=%s\nREMAINING_BLOCKING_CLASSES=%s\nNEXT_DISPUTE_FP=%s\n' \
      "$adj_csv" "$decision_arg" "$rem_all" "$next_dfp"
    [ "$wl_updated" -eq 1 ] && printf 'SCOPE_WHITELIST_UPDATED=1\nSCOPE_BOUNDARY=%s\n' "$scope_clean"
    [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
    _adj_next="fix-remaining"
    _adj_stop=0
    branch_cycle_counts
    if [ -n "$nrk_fp" ]; then
      printf 'RISK_ACCEPTABLE=1\nRISK_CLASSES=%s\nRISK_FP=%s\n' "$nrk_classes" "$nrk_fp"
      if [ "$nrk_mand" = "1" ]; then
        if [ "$MAX_CYCLES" -gt 0 ] && [ "$CYCLES_USED" -gt "$MAX_CYCLES" ] && ! { [ "$dpurpose" = "post-rebase-confirmation" ] && [ -n "$nrk_pbch" ]; }; then
          _adj_stop=1
          _adj_next="stop"
        else
          printf 'RISK_PROMPT_MANDATORY=1\n'
          _adj_next="accept-risk-4r"
          if [ "$MAX_CYCLES" -gt 0 ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ] && [ "$dpurpose" = "post-rebase-confirmation" ]; then
            _adj_stop=1
          fi
        fi
      fi
    elif [ "$MAX_CYCLES" -gt 0 ] && { [ "$CYCLES_USED" -gt "$MAX_CYCLES" ] || { [ "$dpurpose" = "post-rebase-confirmation" ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ]; }; }; then
      _adj_stop=1
      _adj_next="stop"
    fi
    if [ "$_adj_stop" -eq 1 ]; then
      printf 'STOP_REQUIRED=1\nSTOP_REASON=max-cycles-reached\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
        "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
    fi
    printf 'NEXT_ACTION=%s\n' "$_adj_next"
    return 0
  fi

  # Zero blocking findings remain for this round -> transition cleanly.
  cur_dsb=$(snum dirty_since_step_back)
  new_dsb="$cur_dsb"
  [ "$dpurpose" != "post-rebase-confirmation" ] && [ "$new_dsb" -gt 0 ] && new_dsb=$(( new_dsb - 1 ))
  eff_mode="$dmode"
  [ "$eff_mode" = "step-back" ] && eff_mode="full"

  restore_bch="$(sget base_converged_head)"; restore_bcb="$(sget base_converged_base_sha)"
  restore_bcp="$(sget base_converged_skip_p3)"; restore_bcr="$(sget base_converged_round)"
  if [ "$dpurpose" = "post-rebase-confirmation" ] && [ -n "$dpbch" ]; then
    restore_bch="$dpbch"; restore_bcb="$dpbcb"; restore_bcp="$dpbcp"; restore_bcr="$dpbcr"
  fi

  # Never bypass unapproved rule-file edits (4h needs-human).
  if [ "$dro" = "1" ] && [ -n "$drfp" ] && [ "$drfp" != "$(sget rules_ack_fp)" ]; then
    raf=0; [ "$eff_mode" = "full" ] && raf=1
    build_state_file "$tx_dir/state.full" \
      "dirty_since_step_back=$new_dsb" \
      "base_converged_head=$restore_bch" "base_converged_base_sha=$restore_bcb" \
      "base_converged_skip_p3=$restore_bcp" "base_converged_round=$restore_bcr" \
      "dispute_pending_fp=" "dispute_pending_round=" "dispute_pending_head=" "dispute_pending_base_sha=" \
      "dispute_pending_skip_p3=" "dispute_pending_mode=" "dispute_pending_purpose=" \
      "dispute_pending_tree_fp=" "dispute_pending_head_moves=" "dispute_pending_classes=" \
      "dispute_pending_p0=" "dispute_pending_p1=" "dispute_pending_other=" \
      "dispute_pending_rules_open=" "dispute_pending_rules_fp=" \
      "dispute_pending_prev_bch=" "dispute_pending_prev_bcb=" "dispute_pending_prev_bcp=" "dispute_pending_prev_bcr=" \
      "risk_pending_fp=" "risk_pending_round=" "risk_pending_head=" "risk_pending_base_sha=" \
      "risk_pending_skip_p3=" "risk_pending_mode=" "risk_pending_purpose=" "risk_pending_mandatory=" \
      "risk_pending_tree_fp=" "risk_pending_head_moves=" "risk_pending_classes=" \
      "risk_pending_rules_open=" "risk_pending_rules_fp=" \
      "risk_pending_prev_bch=" "risk_pending_prev_bcb=" "risk_pending_prev_bcp=" "risk_pending_prev_bcr=" \
      "p1_appeal_pending_fp=" "p1_appeal_pending_round=" "p1_appeal_pending_head=" "p1_appeal_pending_base_sha=" \
      "p1_appeal_pending_skip_p3=" "p1_appeal_pending_mode=" "p1_appeal_pending_purpose=" \
      "p1_appeal_pending_tree_fp=" "p1_appeal_pending_head_moves=" "p1_appeal_pending_classes=" \
      "p1_appeal_pending_other_classes=" "p1_appeal_pending_rules_open=" "p1_appeal_pending_rules_fp=" \
      "p1_appeal_pending_prev_bch=" "p1_appeal_pending_prev_bcb=" "p1_appeal_pending_prev_bcp=" "p1_appeal_pending_prev_bcr=" \
      "risk_confirm_head=" "risk_confirm_base_sha=" "risk_confirm_skip_p3=" \
      "rules_pending_fp=$drfp" "rules_pending_verdict=needs-human" "rules_pending_round=$dround" \
      "rules_pending_head=$dhead" "rules_pending_base_sha=$dbase" "rules_pending_skip_p3=$dp3" \
      "rules_pending_mode=$eff_mode" "rules_pending_purpose=$dpurpose" "rules_pending_tree_fp=$dtf" "rules_pending_head_moves=$dhm" \
      "rules_pending_risk_accepted_full=$raf"
    commit_tx "$tx_dir" adjudicate-scope
    rm -rf "$tx_dir"
    printf 'ADJUDICATED_CLASSES=%s\nDECISION=%s\nREMAINING_BLOCKING_CLASSES=\n' "$adj_csv" "$decision_arg"
    [ "$wl_updated" -eq 1 ] && printf 'SCOPE_WHITELIST_UPDATED=1\nSCOPE_BOUNDARY=%s\n' "$scope_clean"
    [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
    printf 'RULES_FP=%s\nNEXT_ACTION=needs-human\n' "$drfp"
    return 0
  fi

  rc_h=""; rc_b=""; rc_p=""
  if [ "$eff_mode" = "full" ]; then
    new_cs=2
    next_act="converged"
  else
    new_cs=1
    next_act="confirmation-full"
    rc_h="$dhead"; rc_b="$dbase"; rc_p="$dp3"
  fi
  build_state_file "$tx_dir/state.full" \
    "dirty_since_step_back=$new_dsb" \
    "clean_streak=$new_cs" \
    "last_clean_head=$dhead" "last_clean_base_sha=$dbase" \
    "last_clean_skip_p3=$dp3" "last_clean_mode=$eff_mode" "last_clean_purpose=$dpurpose" \
    "base_converged_head=$restore_bch" "base_converged_base_sha=$restore_bcb" \
    "base_converged_skip_p3=$restore_bcp" "base_converged_round=$restore_bcr" \
    "risk_confirm_head=$rc_h" "risk_confirm_base_sha=$rc_b" "risk_confirm_skip_p3=$rc_p" \
    "dispute_pending_fp=" "dispute_pending_round=" "dispute_pending_head=" "dispute_pending_base_sha=" \
    "dispute_pending_skip_p3=" "dispute_pending_mode=" "dispute_pending_purpose=" \
    "dispute_pending_tree_fp=" "dispute_pending_head_moves=" "dispute_pending_classes=" \
    "dispute_pending_p0=" "dispute_pending_p1=" "dispute_pending_other=" \
    "dispute_pending_rules_open=" "dispute_pending_rules_fp=" \
    "dispute_pending_prev_bch=" "dispute_pending_prev_bcb=" "dispute_pending_prev_bcp=" "dispute_pending_prev_bcr=" \
    "risk_pending_fp=" "risk_pending_round=" "risk_pending_head=" "risk_pending_base_sha=" \
    "risk_pending_skip_p3=" "risk_pending_mode=" "risk_pending_purpose=" "risk_pending_mandatory=" \
    "risk_pending_tree_fp=" "risk_pending_head_moves=" "risk_pending_classes=" \
    "risk_pending_rules_open=" "risk_pending_rules_fp=" \
    "risk_pending_prev_bch=" "risk_pending_prev_bcb=" "risk_pending_prev_bcp=" "risk_pending_prev_bcr=" \
    "p1_appeal_pending_fp=" "p1_appeal_pending_round=" "p1_appeal_pending_head=" "p1_appeal_pending_base_sha=" \
    "p1_appeal_pending_skip_p3=" "p1_appeal_pending_mode=" "p1_appeal_pending_purpose=" \
    "p1_appeal_pending_tree_fp=" "p1_appeal_pending_head_moves=" "p1_appeal_pending_classes=" \
    "p1_appeal_pending_other_classes=" "p1_appeal_pending_rules_open=" "p1_appeal_pending_rules_fp=" \
    "p1_appeal_pending_prev_bch=" "p1_appeal_pending_prev_bcb=" "p1_appeal_pending_prev_bcp=" "p1_appeal_pending_prev_bcr="
  commit_tx "$tx_dir" adjudicate-scope
  rm -rf "$tx_dir"
  printf 'ADJUDICATED_CLASSES=%s\nDECISION=%s\nREMAINING_BLOCKING_CLASSES=\n' "$adj_csv" "$decision_arg"
  [ "$wl_updated" -eq 1 ] && printf 'SCOPE_WHITELIST_UPDATED=1\nSCOPE_BOUNDARY=%s\n' "$scope_clean"
  [ -n "$auto_sess_clean" ] && printf 'AUTONOMOUS_SESSION=%s\n' "$auto_sess_clean"
  printf 'CLEAN_STREAK=%s\nNEXT_ACTION=%s\n' "$new_cs" "$next_act"
}

eval_post_rebase_fast_pass() {
  _pr_old="$1"; _pr_new="$2"; _pr_pre="$3"; _pr_head="$4"
  _pr_ack_fp="${5:-}"; _pr_pending_rv="${6:-}"; _pr_max_disp="${7:-200}"

  PRFP_OK=0
  PRFP_REASON="eval-error"
  PRFP_RULE_ONLY=0
  PRFP_RULES_NEED_HUMAN=0
  PRFP_BASE_COUNT=0
  PRFP_DETAIL=""
  PRFP_FILES=""

  # Condition 1: monotonic base advancement (old != new, old ancestor of new, new ancestor of head, old ancestor of pre)
  if [ "$_pr_old" = "$_pr_new" ]; then
    PRFP_REASON="empty-base-diff"
    PRFP_DETAIL="old-base and new-base resolve to the same commit ($_pr_old)"
    return 0
  fi
  if ! git -C "$ROOT" merge-base --is-ancestor "$_pr_old" "$_pr_new" 2>/dev/null; then
    PRFP_REASON="non-ancestor-base"
    PRFP_DETAIL="old-base ($_pr_old) is not an ancestor of new-base ($_pr_new)"
    return 0
  fi
  if ! git -C "$ROOT" merge-base --is-ancestor "$_pr_new" "$_pr_head" 2>/dev/null; then
    PRFP_REASON="non-ancestor-base"
    PRFP_DETAIL="new-base ($_pr_new) is not an ancestor of head ($_pr_head)"
    return 0
  fi
  if ! git -C "$ROOT" merge-base --is-ancestor "$_pr_old" "$_pr_pre" 2>/dev/null; then
    PRFP_REASON="non-ancestor-base"
    PRFP_DETAIL="old-base ($_pr_old) is not an ancestor of pre-head ($_pr_pre)"
    return 0
  fi

  # Condition 4 (pre-scan via review-rules.sh) + authoritative rule-file scan on old..new
  _pr_scan_pre=$(mktemp "${TMPDIR:-/tmp}/t3-cr-prfp-pre.XXXXXX") || { PRFP_REASON="eval-error"; PRFP_DETAIL="mktemp failed"; return 0; }
  _pr_scan_post=$(mktemp "${TMPDIR:-/tmp}/t3-cr-prfp-post.XXXXXX") || { rm -f "$_pr_scan_pre"; PRFP_REASON="eval-error"; PRFP_DETAIL="mktemp failed"; return 0; }
  _pr_scan_base=$(mktemp "${TMPDIR:-/tmp}/t3-cr-prfp-base.XXXXXX") || { rm -f "$_pr_scan_pre" "$_pr_scan_post"; PRFP_REASON="eval-error"; PRFP_DETAIL="mktemp failed"; return 0; }

  _pr_pre_rfp=""
  _pr_post_rfp=""
  if ! (cd "$ROOT" && bash "$RULES" scan "$_pr_old" "$_pr_pre" > "$_pr_scan_pre") \
    || ! _pr_pre_rfp=$(cd "$ROOT" && bash "$RULES" fp "$_pr_old" "$_pr_pre" --from-scan "$_pr_scan_pre") \
    || ! (cd "$ROOT" && bash "$RULES" scan "$_pr_new" "$_pr_head" > "$_pr_scan_post") \
    || ! _pr_post_rfp=$(cd "$ROOT" && bash "$RULES" fp "$_pr_new" "$_pr_head" --from-scan "$_pr_scan_post") \
    || ! (cd "$ROOT" && bash "$RULES" scan "$_pr_old" "$_pr_new" > "$_pr_scan_base"); then
    rm -f "$_pr_scan_pre" "$_pr_scan_post" "$_pr_scan_base"
    PRFP_REASON="rule-scan-failed"
    PRFP_DETAIL="review-rules.sh scan failed"
    return 0
  fi

  if [ "$_pr_pending_rv" = "needs-human" ]; then
    PRFP_RULES_NEED_HUMAN=1
  elif [ -n "$_pr_pre_rfp" ] && [ "$_pr_pre_rfp" != "$_pr_ack_fp" ]; then
    PRFP_RULES_NEED_HUMAN=1
  elif [ -n "$_pr_post_rfp" ] && [ "$_pr_post_rfp" != "$_pr_ack_fp" ]; then
    PRFP_RULES_NEED_HUMAN=1
  fi

  # Conditions 2, 3, 5, 6: deterministic raw+binary diff inspection via Perl
  _pr_out=$(perl -MDigest::SHA -e '
    use strict;
    use warnings;

    my ($root, $old, $new, $pre, $head, $scan_base_file, $rules_need_human, $max_disp_arg) = @ARGV;

    sub esc_line {
      my ($s) = @_;
      $s =~ s/\\/\\\\/g;
      $s =~ s/\n/\\n/g;
      $s =~ s/\r/\\r/g;
      $s =~ s/\t/\\t/g;
      return $s;
    }

    sub is_rule_path {
      my ($p) = @_;
      my $base = $p;
      $base =~ s{\A.*/}{}s;
      my $lb = lc($base);
      return ($lb eq "review.md" || $lb eq "agents.md" || $lb eq "agents.override.md" || $lb eq "claude.md") ? 1 : 0;
    }

    sub is_hard_blacklisted {
      my ($p) = @_;
      my $base = $p;
      $base =~ s{\A.*/}{}s;
      my $lb = lc($base);
      return 1 if $lb eq ".t3-cr-loop.json" || $lb eq ".t3-test-policy.json"
               || $lb eq ".gitattributes" || $lb eq ".gitignore" || $lb eq ".gitmodules";
      my $lp = lc($p);
      return 1 if $lp =~ m{(?:\A|/)\.github(?:/|\z)};
      return 1 if $lp =~ m{(?:\A|/)scripts(?:/|\z)};
      return 0;
    }

    sub is_whitelisted_doc {
      my ($p) = @_;
      return 0 if !defined($p) || $p eq "";
      return 0 if $p =~ /[\x00-\x1f\x7f\\]/;
      return 0 if $p =~ m{\A/};
      return 0 if $p =~ m{(?:\A|/)\.\.(?:/|\z)};
      if ($p =~ m{\A\.trellis/tasks/(.+)\z}) {
        my $rem = $1;
        return 0 if $rem =~ m{(?:\A|/)\.};
        return ($rem =~ m{\.(?:md|txt|json|jsonl|png|jpe?g|gif|webp|svg)\z}i) ? 1 : 0;
      }
      if ($p =~ m{\Adocs/(.+)\z}) {
        my $rem = $1;
        return 0 if $rem =~ m{(?:\A|/)\.};
        return ($rem =~ m{\.(?:md|mdx|txt|rst|adoc|png|jpe?g|gif|webp|svg|pdf|mmd)\z}i) ? 1 : 0;
      }
      return 1 if $p =~ m{\AREADME[^/]*\.md\z};
      return 1 if $p =~ m{\ACHANGELOG(?:[._-][^/]+)?\.md\z};
      return 0;
    }

    sub git_stream_sha256 {
      my ($r, @args) = @_;
      open(my $fh, "-|", "git", "-C", $r, @args) or die "cannot spawn git @args: $!\n";
      binmode($fh, ":raw");
      my $sha = Digest::SHA->new(256);
      $sha->addfile($fh);
      close($fh) or die "git @args failed (exit $?)\n";
      return $sha->hexdigest;
    }

    sub git_name_only_z {
      my ($r, $a, $b) = @_;
      open(my $fh, "-|", "git", "-C", $r, "diff", "--name-only", "-z",
           "--no-relative", "--no-renames", "--no-ext-diff", "--no-textconv",
           "--ignore-submodules=none", $a, $b, "--")
        or die "cannot spawn git diff --name-only: $!\n";
      binmode($fh, ":raw");
      local $/ = "\0";
      my @paths;
      while (defined(my $p = <$fh>)) {
        chomp $p;
        push @paths, $p if length($p);
      }
      close($fh) or die "git diff --name-only failed (exit $?)\n";
      return @paths;
    }

    # 1. Enumerate old..new with -M rename detection and raw modes
    open(my $rfh, "-|", "git", "-C", $root, "diff", "--raw", "-z", "-M",
         "--no-relative", "--no-ext-diff", "--no-textconv",
         "--ignore-submodules=none", "--no-abbrev", $old, $new, "--")
      or die "cannot spawn git diff --raw: $!\n";
    binmode($rfh, ":raw");
    local $/ = "\0";

    my (@file_lines, @rule_files, @blacklisted_files, @bad_mode_files, @nondoc_files);
    my (%base_paths, %base_paths_lc, %seen_rule);
    my ($entry_cnt, $doc_hits, $rule_hits, $blacklist_hits, $mode_hits, $nondoc_hits) = (0, 0, 0, 0, 0, 0);

    while (defined(my $hdr = <$rfh>)) {
      chomp $hdr;
      next if $hdr eq "";
      $hdr =~ /\A:([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40,64}) ([0-9a-f]{40,64}) ([A-Z][0-9]*)\z/
        or die "unexpected git diff --raw header: $hdr\n";
      my ($om, $nm, $oo, $no, $st) = ($1, $2, $3, $4, $5);
      my $p1 = <$rfh>;
      defined $p1 or die "truncated path in git diff --raw\n";
      chomp $p1;
      my @endpoints = ($p1);
      my $disp;
      if ($st =~ /\A[RC]/) {
        my $p2 = <$rfh>;
        defined $p2 or die "truncated rename dst in git diff --raw\n";
        chomp $p2;
        push @endpoints, $p2;
        $disp = "$st " . esc_line($p1) . " -> " . esc_line($p2);
      } else {
        $disp = "$st " . esc_line($p1);
      }
      $entry_cnt++;
      push @file_lines, $disp;

      my $mode_ok = (($st =~ /\A(?:A|M|D|R[0-9]+)\z/)
                     && ($om eq "000000" || $om eq "100644")
                     && ($nm eq "000000" || $nm eq "100644")) ? 1 : 0;
      if (!$mode_ok) {
        $mode_hits++;
        push @bad_mode_files, "$disp ($om->$nm)";
      }

      my $entry_all_doc = $mode_ok;
      for my $ep (@endpoints) {
        $base_paths{$ep} = 1;
        $base_paths_lc{lc($ep)} = 1;
        if (is_rule_path($ep)) {
          $rule_hits++;
          $entry_all_doc = 0;
          my $e = esc_line($ep);
          push @rule_files, $e unless $seen_rule{$e}++;
        } elsif (is_hard_blacklisted($ep)) {
          $blacklist_hits++;
          $entry_all_doc = 0;
          push @blacklisted_files, esc_line($ep);
        } elsif (!is_whitelisted_doc($ep)) {
          $nondoc_hits++;
          $entry_all_doc = 0;
          push @nondoc_files, esc_line($ep);
        }
      }
      $doc_hits++ if $entry_all_doc;
    }
    close($rfh) or die "git diff --raw failed (exit $?)\n";

    # 2. Cross-check against review-rules.sh scan output on old..new (single source of truth)
    if (open(my $sfh, "<:raw", $scan_base_file)) {
      local $/ = "\n";
      while (my $line = <$sfh>) {
        chomp $line;
        next unless length($line);
        my @cols = split(/\t/, $line, 8);
        my $rp = defined($cols[7]) ? $cols[7] : $line;
        if (!$seen_rule{$rp}++) {
          $rule_hits++;
          push @rule_files, $rp;
        } elsif ($rule_hits == 0) {
          $rule_hits++;
        }
      }
      close($sfh);
    } else {
      die "cannot read review-rules scan file: $!\n";
    }

    # 3. Condition 5: Path disjointness between old..new and branch diff (old..pre and new..head)
    my (@overlap_files, %seen_ov);
    for my $bp (git_name_only_z($root, $old, $pre), git_name_only_z($root, $new, $head)) {
      if (exists $base_paths{$bp} || exists $base_paths_lc{lc($bp)}) {
        my $e = esc_line($bp);
        push @overlap_files, $e unless $seen_ov{$e}++;
      }
    }

    # 4. Condition 6: Branch net semantic zero drift (exact --raw tree diff + normalized --binary diff)
    my $raw_pre  = git_stream_sha256($root, "diff", "--raw", "-z", "--no-relative", "--no-renames",
                                     "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                                     "--no-abbrev", $old, $pre, "--");
    my $raw_post = git_stream_sha256($root, "diff", "--raw", "-z", "--no-relative", "--no-renames",
                                     "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                                     "--no-abbrev", $new, $head, "--");
    my $bin_pre  = git_stream_sha256($root, "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
                                     "diff", "--binary", "--full-index", "--no-color", "--no-relative",
                                     "--no-renames", "--no-ext-diff", "--no-textconv",
                                     "--ignore-submodules=none", "--src-prefix=a/", "--dst-prefix=b/",
                                     $old, $pre, "--");
    my $bin_post = git_stream_sha256($root, "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
                                     "diff", "--binary", "--full-index", "--no-color", "--no-relative",
                                     "--no-renames", "--no-ext-diff", "--no-textconv",
                                     "--ignore-submodules=none", "--src-prefix=a/", "--dst-prefix=b/",
                                     $new, $head, "--");
    my $patch_equal = ($raw_pre eq $raw_post && $bin_pre eq $bin_post) ? 1 : 0;

    # Optional informational hint: rule-only + non-rule doc rebase with clean disjoint patch
    my $rule_only = ($rule_hits > 0 && $blacklist_hits == 0 && $mode_hits == 0 && $nondoc_hits == 0
                     && @overlap_files == 0 && $patch_equal == 1) ? 1 : 0;

    my ($fast_pass, $reason, $detail) = (0, "empty-base-diff", "");
    my $sample = sub {
      my ($arr) = @_;
      my @s = @$arr > 5 ? (@{$arr}[0..4], "...(+" . (@$arr - 5) . " more)") : @$arr;
      return join(", ", @s);
    };

    if ($entry_cnt == 0) {
      $reason = "empty-base-diff";
      $detail = "no file changes between old-base and new-base";
    } elsif ($rule_hits > 0) {
      $reason = "rule-file-changed";
      $detail = "authoritative rule file changed in old..new: " . $sample->(\@rule_files);
    } elsif ($blacklist_hits > 0) {
      $reason = "blacklisted-path";
      $detail = "hard-blacklisted path changed in old..new: " . $sample->(\@blacklisted_files);
    } elsif ($mode_hits > 0) {
      $reason = "non-regular-file-mode";
      $detail = "non-regular or executable file mode in old..new: " . $sample->(\@bad_mode_files);
    } elsif ($nondoc_hits > 0) {
      $reason = "non-doc-path";
      $detail = "non-whitelisted path changed in old..new: " . $sample->(\@nondoc_files);
    } elsif ($rules_need_human eq "1") {
      $reason = "branch-rules-need-human";
      $detail = "branch has unconfirmed rule-file edits (RULES_NEED_HUMAN=1)";
    } elsif (@overlap_files > 0) {
      $reason = "path-overlap";
      $detail = "changed paths overlap between base and branch: " . $sample->(\@overlap_files);
    } elsif (!$patch_equal) {
      $reason = "patch-drift";
      $detail = "branch net binary diff changed after rebase";
    } elsif ($doc_hits > 0) {
      $fast_pass = 1;
      $reason = "ok";
      $detail = "";
    }

    print "FAST_PASS=$fast_pass\n";
    print "REASON=$reason\n";
    print "RULE_ONLY_REBASE=$rule_only\n";
    print "BASE_FILES_COUNT=$entry_cnt\n";
    print "DETAIL=$detail\n" if length($detail);
    my $max_disp = (defined($max_disp_arg) && $max_disp_arg =~ /\A[0-9]+\z/) ? int($max_disp_arg) : 200;
    my $shown = 0;
    for my $fl (@file_lines) {
      last if $max_disp > 0 && $shown >= $max_disp;
      print "BASE_FILE| $fl\n";
      $shown++;
    }
    if ($max_disp > 0 && @file_lines > $max_disp) {
      print "BASE_FILE| ... (+" . (@file_lines - $max_disp) . " more)\n";
    }
  ' -- "$ROOT" "$_pr_old" "$_pr_new" "$_pr_pre" "$_pr_head" "$_pr_scan_base" "$PRFP_RULES_NEED_HUMAN" "$_pr_max_disp" 2>/dev/null)
  _pr_rc=$?
  rm -f "$_pr_scan_pre" "$_pr_scan_post" "$_pr_scan_base"
  if [ "$_pr_rc" -ne 0 ] || [ -z "$_pr_out" ]; then
    PRFP_OK=0
    PRFP_REASON="eval-error"
    PRFP_DETAIL="post-rebase fast-pass evaluator failed"
    return 0
  fi

  PRFP_OK=$(printf '%s\n' "$_pr_out" | sed -n 's/^FAST_PASS=//p' | head -n 1)
  PRFP_REASON=$(printf '%s\n' "$_pr_out" | sed -n 's/^REASON=//p' | head -n 1)
  PRFP_RULE_ONLY=$(printf '%s\n' "$_pr_out" | sed -n 's/^RULE_ONLY_REBASE=//p' | head -n 1)
  PRFP_BASE_COUNT=$(printf '%s\n' "$_pr_out" | sed -n 's/^BASE_FILES_COUNT=//p' | head -n 1)
  PRFP_DETAIL=$(printf '%s\n' "$_pr_out" | sed -n 's/^DETAIL=//p' | head -n 1)
  PRFP_FILES=$(printf '%s\n' "$_pr_out" | sed -n 's/^BASE_FILE| //p')
  [ "$PRFP_OK" = "1" ] || PRFP_OK=0
  [ -n "$PRFP_REASON" ] || PRFP_REASON="eval-error"
  [ "$PRFP_RULE_ONLY" = "1" ] || PRFP_RULE_ONLY=0
  is_uint "$PRFP_BASE_COUNT" || PRFP_BASE_COUNT=0
}

cmd_post_rebase_check() {
  old_arg=""; new_arg=""; pre_arg=""; head_arg="HEAD"; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --old-base) [ $# -ge 2 ] || die "post-rebase-check: --old-base requires a ref"; old_arg="$2"; shift 2 ;;
      --new-base) [ $# -ge 2 ] || die "post-rebase-check: --new-base requires a ref"; new_arg="$2"; shift 2 ;;
      --pre-head) [ $# -ge 2 ] || die "post-rebase-check: --pre-head requires a ref"; pre_arg="$2"; shift 2 ;;
      --head) [ $# -ge 2 ] || die "post-rebase-check: --head requires a ref"; head_arg="$2"; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "post-rebase-check: unknown arg $1" ;;
    esac
  done
  [ -n "$old_arg" ] || die "post-rebase-check: --old-base <ref> is required"
  [ -n "$new_arg" ] || die "post-rebase-check: --new-base <ref> is required"
  [ -n "$pre_arg" ] || die "post-rebase-check: --pre-head <ref> is required"

  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not inside a git work tree"
  ROOT=$(git rev-parse --show-toplevel) || die "cannot resolve repository root"
  old_sha=$(git -C "$ROOT" rev-parse --verify --quiet "$old_arg^{commit}") || die "post-rebase-check: --old-base '$old_arg' does not resolve to a commit"
  new_sha=$(git -C "$ROOT" rev-parse --verify --quiet "$new_arg^{commit}") || die "post-rebase-check: --new-base '$new_arg' does not resolve to a commit"
  pre_sha=$(git -C "$ROOT" rev-parse --verify --quiet "$pre_arg^{commit}") || die "post-rebase-check: --pre-head '$pre_arg' does not resolve to a commit"
  head_sha=$(git -C "$ROOT" rev-parse --verify --quiet "$head_arg^{commit}") || die "post-rebase-check: --head '$head_arg' does not resolve to a commit"

  # Pure read-only lookup of branch rule-ack state (never creates STATE_DIR or locks)
  ack_fp=""; pending_rv=""
  BRANCH=$(git -C "$ROOT" branch --show-current 2>/dev/null || true)
  if [ -n "$BRANCH" ]; then
    common=$(resolve_git_common_dir "$ROOT" 2>/dev/null || true)
    if [ -n "$common" ] && [ -d "$common" ]; then
      KEY=$(branch_state_key "$BRANCH")
      STATE_DIR="$common/t3-cr-loop/$KEY"
      STATE="$STATE_DIR/state"
      if [ -e "$STATE_DIR/pending.tx" ] || [ -L "$STATE_DIR/pending.tx" ]; then
        printf 'FAST_PASS=0\nREASON=pending-tx-recovery-needed\nRULE_ONLY_REBASE=0\nOLD_BASE=%s\nNEW_BASE=%s\nPRE_HEAD=%s\nHEAD=%s\nRULES_NEED_HUMAN=0\nBASE_FILES_COUNT=0\nDETAIL=pending transaction recovery needed (run next/init first)\n' \
          "$old_sha" "$new_sha" "$pre_sha" "$head_sha"
        exit 1
      fi
      if [ -f "$STATE" ] && [ ! -L "$STATE" ] && [ "$(sget branch)" = "$BRANCH" ]; then
        ack_fp=$(sget rules_ack_fp)
        pending_rv=$(sget rules_pending_verdict)
      fi
    fi
  fi

  eval_post_rebase_fast_pass "$old_sha" "$new_sha" "$pre_sha" "$head_sha" "$ack_fp" "$pending_rv" 200

  printf 'FAST_PASS=%s\nREASON=%s\nRULE_ONLY_REBASE=%s\nOLD_BASE=%s\nNEW_BASE=%s\nPRE_HEAD=%s\nHEAD=%s\nRULES_NEED_HUMAN=%s\nBASE_FILES_COUNT=%s\n' \
    "$PRFP_OK" "$PRFP_REASON" "$PRFP_RULE_ONLY" "$old_sha" "$new_sha" "$pre_sha" "$head_sha" "$PRFP_RULES_NEED_HUMAN" "$PRFP_BASE_COUNT"
  [ -n "$PRFP_DETAIL" ] && printf 'DETAIL=%s\n' "$PRFP_DETAIL"
  if [ -n "$PRFP_FILES" ]; then
    printf '%s\n' "$PRFP_FILES" | sed 's/^/BASE_FILE| /'
  fi
  [ "$PRFP_OK" = "1" ] && return 0 || exit 1
}

cmd_mark_converged() {
  resolve_paths; ensure_state
  post_rebase=0; post_rebase_fp=0; base_arg=""; round_arg=""; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --post-rebase) post_rebase=1; shift ;;
      --post-rebase-fast-pass) post_rebase_fp=1; shift ;;
      --base) [ $# -ge 2 ] || die "mark-converged: --base requires a ref"; base_arg="$2"; shift 2 ;;
      --round) [ $# -ge 2 ] || die "mark-converged: --round requires a round dir"; round_arg="$2"; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "mark-converged: unknown arg $1" ;;
    esac
  done
  if [ "$post_rebase" -eq 1 ] && [ "$post_rebase_fp" -eq 1 ]; then
    die "mark-converged: cannot pass both --post-rebase and --post-rebase-fast-pass"
  fi
  if [ "$post_rebase_fp" -eq 1 ] && [ -n "$round_arg" ]; then
    die "mark-converged --post-rebase-fast-pass: --round is not valid with fast-pass"
  fi
  resolve_knobs "$ign_arg"
  head=$(git rev-parse HEAD) || die "mark-converged: cannot resolve HEAD"
  short_head=$(git rev-parse --short HEAD)
  base_sha=""
  if [ -n "$base_arg" ]; then
    base_sha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "mark-converged: --base '$base_arg' does not resolve"
  fi
  lfr=$(snum latest_finished_round)

  if [ "$post_rebase_fp" -eq 1 ]; then
    [ -z "$ACTIVE_ROUND" ] || die "mark-converged --post-rebase-fast-pass: active round is open ($ACTIVE_ROUND) — finish or cancel it first"
    _mc_all=$(git --no-optional-locks status --porcelain --untracked-files=all --ignore-submodules=none 2>/dev/null) || die "mark-converged --post-rebase-fast-pass: git status failed"
    _mc_rest=$(printf '%s\n' "$_mc_all" | grep -vE '^\?\? \.cr-loop-handoff-round-[0-9]+\.md$' | grep -v '^$')
    [ -z "$_mc_rest" ] || die "mark-converged --post-rebase-fast-pass: working tree is not clean"
    read_convergence
    [ -n "$bch" ] && [ -n "$conv_head" ] && [ -n "$conv_base" ] || die "mark-converged --post-rebase-fast-pass: no valid prior convergence record exists${CONV_ERR:+ ($CONV_ERR)}"
    [ -n "$base_sha" ] || die "mark-converged --post-rebase-fast-pass: --base <ref> is required"
    if [ "$(sget rel_rebased_in_8_0)" = "1" ]; then
      rel_tb=$(sget rel_target_base_sha)
      if [ -n "$rel_tb" ]; then
        [ "$base_sha" = "$rel_tb" ] || die "mark-converged --post-rebase-fast-pass: base ($base_sha) does not match Step 8.0 target ($rel_tb)"
      fi
    fi
    # Independently re-verify all 6 deterministic fast-pass invariants against recorded convergence state (0 = full file list for ledger audit)
    eval_post_rebase_fast_pass "$conv_base" "$base_sha" "$conv_head" "$head" "$(sget rules_ack_fp)" "$(sget rules_pending_verdict)" 0
    if [ "$PRFP_OK" != "1" ]; then
      die "mark-converged --post-rebase-fast-pass: refused ($PRFP_REASON${PRFP_DETAIL:+ — $PRFP_DETAIL}); run 1 full post-rebase-confirmation round"
    fi
    if [ -n "$prh" ]; then bcp="$prp"; fi  # the prior evidence, a stricter record may lie behind it
    tx_dir="$STATE_DIR/tx-conv.$$"
    mkdir -p "$tx_dir" || die "cannot create $tx_dir"
    pre_short=$(git rev-parse --short "$conv_head" 2>/dev/null || printf '%s' "$conv_head")
    old_short=$(git rev-parse --short "$conv_base" 2>/dev/null || printf '%s' "$conv_base")
    new_short=$(git rev-parse --short "$base_sha" 2>/dev/null || printf '%s' "$base_sha")
    {
      cat "$LEDGER"
      printf '\n## Converged (post-rebase fast-pass; deterministic non-rule doc rebase, no full model round) at %s — %s (prior convergence: %s, old_base: %s, new_base: %s)\n' \
        "$short_head" "$(now_utc)" "$pre_short" "$old_short" "$new_short"
      printf -- '- oldBase..newBase files (%s):\n' "$PRFP_BASE_COUNT"
      if [ -n "$PRFP_FILES" ]; then
        printf '%s\n' "$PRFP_FILES" | sed 's/^/  - /'
      fi
    } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare converged ledger"; }
    build_state_file "$tx_dir/state.full" \
      "post_rebase_confirmed_head=$head" "post_rebase_confirmed_base_sha=$base_sha" "post_rebase_confirmed_skip_p3=$bcp" "post_rebase_confirmed_round=fast-pass" \
      "cycle_open=0" "dirty_since_step_back=0" "step_backs_done=0" "rounds_in_cycle=0" "reopen_breached=" \
      "baseline_diff_lines=" "baseline_diff_base_sha=" \
      "dispute_pending_fp=" "dispute_pending_classes="
  elif [ "$post_rebase" -eq 1 ]; then
    read_convergence
    [ -n "$bch" ] || die "mark-converged --post-rebase: no valid prior convergence record exists${CONV_ERR:+ ($CONV_ERR)}"
    [ -n "$base_sha" ] || die "mark-converged --post-rebase: --base <ref> is required"
    if [ -n "$round_arg" ]; then
      rd=$(validate_round_dir "$round_arg"); rn=$(mget "$rd" round)
      [ "$rn" = "$lfr" ] || die "mark-converged --post-rebase: --round ($rn) is not latest finished round ($lfr)"
    else
      rn="$lfr"
      rd="$STATE_DIR/rounds/$(printf '%03d' "$lfr")-post-rebase-confirmation"
      [ -d "$rd" ] && [ -f "$rd/meta" ] || die "mark-converged --post-rebase: latest finished round ($lfr) is not a post-rebase-confirmation round"
    fi
    [ "$(mget "$rd" purpose)" = "post-rebase-confirmation" ] || die "mark-converged --post-rebase: round $rn purpose must be post-rebase-confirmation (got '$(mget "$rd" purpose)')"
    [ "$(mget "$rd" reviewed_head)" = "$head" ] || die "mark-converged --post-rebase: round $rn HEAD mismatch"
    [ "$(mget "$rd" base_sha)" = "$base_sha" ] || die "mark-converged --post-rebase: round $rn base mismatch"
    if [ "$(sget rel_rebased_in_8_0)" = "1" ]; then
      rel_tb=$(sget rel_target_base_sha)
      if [ -n "$rel_tb" ]; then
        [ "$base_sha" = "$rel_tb" ] || die "mark-converged --post-rebase: base ($base_sha) does not match Step 8.0 target ($rel_tb)"
      fi
    fi
    [ "$(sget last_clean_head)" = "$head" ] || die "mark-converged --post-rebase: HEAD has no clean confirmation round"
    [ "$(sget last_clean_base_sha)" = "$base_sha" ] || die "mark-converged --post-rebase: base mismatch"
    lcp=$(sget last_clean_skip_p3)
    policy_matches "$lcp" || die "mark-converged --post-rebase: $POLICY_ERR"
    [ "$(sget last_clean_mode)" = "full" ] || die "mark-converged --post-rebase: confirmation round must be full"
    # Idempotent replay if this exact post-rebase confirmation was already recorded.
    if [ -n "$prh" ] && [ "$prh" = "$head" ] && [ "$prb" = "$base_sha" ] && [ "$prr" = "$rn" ] && policy_matches "$prp"; then
      branch_cycle_counts
      printf 'IDEMPOTENT_REPLAY=1\nPOST_REBASE_CONFIRMED=1\nCONVERGED=%s\nBASE_SHA=%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
        "$head" "$base_sha" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
      return 0
    fi
    tx_dir="$STATE_DIR/tx-conv.$$"
    mkdir -p "$tx_dir" || die "cannot create $tx_dir"
    case "$lcp" in ui-light-v1:*) bcp="$lcp" ;; esac  # not the tier of the prior convergence
    bch_short=$(git rev-parse --short "$bch" 2>/dev/null || printf '%s' "$bch")
    {
      cat "$LEDGER"
      printf '\n## Converged (post-rebase 1-round full confirmation) at %s — %s (prior convergence: %s, base: %s, round: %s)\n' \
        "$short_head" "$(now_utc)" "$bch_short" "$(git rev-parse --short "$base_sha")" "$rn"
    } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare converged ledger"; }
    build_state_file "$tx_dir/state.full" \
      "post_rebase_confirmed_head=$head" "post_rebase_confirmed_base_sha=$base_sha" "post_rebase_confirmed_skip_p3=$bcp" "post_rebase_confirmed_round=$rn" \
      "cycle_open=0" "dirty_since_step_back=0" "step_backs_done=0" "rounds_in_cycle=0" "reopen_breached=" \
      "baseline_diff_lines=" "baseline_diff_base_sha=" \
      "dispute_pending_fp=" "dispute_pending_classes="
  else
    cs=$(snum clean_streak)
    read_convergence
    # Unified idempotent replay: if post-rebase confirmation already holds for this HEAD/base/policy,
    # return idempotently without clearing post_rebase_confirmed_* or double-counting cycles.
    if [ -n "$bch" ] && [ -n "$prh" ] && [ "$prh" = "$head" ] && { [ -z "$base_sha" ] || [ "$prb" = "$base_sha" ]; }; then
      branch_cycle_counts
      printf 'IDEMPOTENT_REPLAY=1\nPOST_REBASE_CONFIRMED=1\nCONVERGED=%s\nBASE_SHA=%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
        "$head" "$prb" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
      return 0
    fi
    closure_policy=$(sget last_clean_skip_p3); closure_note=""
    [ "$cs" -eq 0 ] || policy_matches "$closure_policy" || die "mark-converged: $POLICY_ERR"
    if routine_ready "$cs" "$base_sha"; then
      case "$closure_policy" in ui-light-v1:*) ;; *) closure_policy="v1:$closure_policy" ;; esac
      closure_policy="routine-$closure_policy"
      closure_note=", routine: $(sget routine_basis)"
    else
      [ "$cs" -ge 2 ] || die "mark-converged: requires clean_streak >= 2 (got $cs)"
      [ "$(sget last_clean_mode)" = "full" ] || die "mark-converged: second clean round must be full (got '$(sget last_clean_mode)')"
    fi
    [ "$(sget last_clean_head)" = "$head" ] || die "mark-converged: HEAD mismatch"
    lcb=$(sget last_clean_base_sha)
    if [ -n "$base_sha" ]; then [ "$lcb" = "$base_sha" ] || die "mark-converged: --base mismatch"; fi
    # Idempotent replay if this exact base convergence was already recorded (never double-count cycles).
    if [ "$(sget base_converged_head)" = "$head" ] && \
       [ "$(sget base_converged_base_sha)" = "$lcb" ] && \
       [ "$(sget base_converged_skip_p3)" = "$closure_policy" ] && \
       [ "$(sget base_converged_round)" = "$lfr" ] && \
       [ -z "$(sget post_rebase_confirmed_head)" ]; then
      branch_cycle_counts
      printf 'IDEMPOTENT_REPLAY=1\nCONVERGED=%s\nBASE_SHA=%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
        "$head" "$lcb" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
      return 0
    fi
    # Reject recording unrecorded post-rebase confirmation evidence as an ordinary cycle.
    if [ "$(sget last_clean_purpose)" = "post-rebase-confirmation" ] || \
       { [ -z "$(sget last_clean_purpose)" ] && [ "$(sget last_reviewed_purpose)" = "post-rebase-confirmation" ] && [ "$(sget last_reviewed_head)" = "$head" ]; }; then
      die "mark-converged: latest clean round is post-rebase-confirmation — use mark-converged --post-rebase --base <ref>"
    fi
    eval_cycle_budget "$head" "$lcb" "$cs" ""
    if [ "$CB_OVER_BUDGET" -eq 1 ]; then
      die "mark-converged: branch reached hard cross-cycle budget ($CYCLES_USED/$MAX_CYCLES; STOP_REASON=max-cycles-reached)"
    fi
    if [ "$CB_ESC_UPGRADE" -eq 1 ]; then
      new_c_completed="$C_COMPLETED"
      new_c_started="$C_STARTED"
    else
      new_c_completed=$(( C_COMPLETED + 1 ))
      new_c_started="$C_STARTED"
      if [ "$new_c_started" -lt "$new_c_completed" ]; then
        new_c_started="$new_c_completed"
      fi
      if [ "$MAX_CYCLES" -gt 0 ] && { [ "$new_c_started" -gt "$MAX_CYCLES" ] || [ "$new_c_completed" -gt "$MAX_CYCLES" ]; }; then
        die "mark-converged: branch reached hard cross-cycle budget ($new_c_started/$MAX_CYCLES; STOP_REASON=max-cycles-reached)"
      fi
    fi
    tx_dir="$STATE_DIR/tx-conv.$$"
    mkdir -p "$tx_dir" || die "cannot create $tx_dir"
    {
      cat "$LEDGER"
      printf '\n## Converged at %s — %s (rounds so far: %s, step-backs: %s, cycles completed: %s%s)\n' \
        "$short_head" "$(now_utc)" "$(snum rounds_total)" "$(snum step_backs_done)" "$new_c_completed" "$closure_note"
    } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare converged ledger"; }
    build_state_file "$tx_dir/state.full" \
      "base_converged_head=$head" "base_converged_base_sha=$lcb" "base_converged_skip_p3=$closure_policy" "base_converged_round=$lfr" \
      "post_rebase_confirmed_head=" "post_rebase_confirmed_base_sha=" "post_rebase_confirmed_skip_p3=" "post_rebase_confirmed_round=" \
      "cycle_open=0" "cycles_started=$new_c_started" "cycles_completed=$new_c_completed" \
      "dirty_since_step_back=0" "step_backs_done=0" "rounds_in_cycle=0" "reopen_breached=" \
      "baseline_diff_lines=" "baseline_diff_base_sha=" \
      "dispute_pending_fp=" "dispute_pending_classes="
  fi
  commit_tx "$tx_dir" mark-converged
  rm -rf "$tx_dir"
  branch_cycle_counts
  if [ "$post_rebase" -eq 1 ] || [ "$post_rebase_fp" -eq 1 ]; then conv_base="$base_sha"; else conv_base="$lcb"; fi
  printf 'CONVERGED=%s\nBASE_SHA=%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
    "$head" "$conv_base" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED"
  if [ "$post_rebase_fp" -eq 1 ]; then
    printf 'POST_REBASE_FAST_PASS=1\nBASE_FILES_COUNT=%s\n' "$PRFP_BASE_COUNT"
  fi
}

cmd_diagnose() {
  resolve_paths
  base_arg=""; ign_arg=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --base) [ $# -ge 2 ] || die "diagnose: --base requires a value"; base_arg="$2"; shift 2 ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "diagnose: unknown arg $1" ;;
    esac
  done
  resolve_knobs "$ign_arg"
  base_sha=""
  if [ -n "$base_arg" ]; then
    base_sha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "diagnose: --base '$base_arg' does not resolve"
  fi

  # Strictly read-only: never create $STATE_DIR, state, ledger, lock, or replay pending.tx!
  if [ ! -d "$STATE_DIR" ] && [ -d "$STATE_DIR.reset-staged" ] && [ ! -L "$STATE_DIR.reset-staged" ]; then
    printf 'BRANCH=%s\nCR_LOOP_TIER=%s\nRISK_PROMPT_ROUND=%s\nSTATE_STATUS=pending-tx-recovery-needed\nPENDING_TX=1\nROUNDS_IN_CYCLE=0/%s\nCYCLES_IN_BRANCH=0/%s\nCYCLES_STARTED=0\nCYCLES_COMPLETED=0\nMAX_CYCLES=%s\nMAX_CYCLES_REACHED=0\nDIRTY_SINCE_STEP_BACK=0/%s\nSTEP_BACKS_DONE=0/%s\nMAX_CLASS_REOPENS=%s\n' \
      "$BRANCH" "$CR_TIER" "$RISK_PROMPT_ROUND" "$MAX_ROUNDS" "$MAX_CYCLES" "$MAX_CYCLES" "$ROUND_CAP" "$MAX_STEP_BACKS" "$MAX_CLASS_REOPENS"
    printf 'RISK_ACCEPTABLE=0\nRISK_CLASSES=\nRISK_FP=\nRISK_STALE_REASON=staged reset recovery needed — run a locked state command (e.g. init/next) first\nP1_APPEAL_ELIGIBLE=0\nP1_APPEAL_CLASSES=\nP1_APPEAL_FP=\nDIAGNOSIS=pending-tx-recovery-needed\nRECOMMENDED_EXITS=recover-pending-tx-via-init | human-takeover\n'
    return 0
  fi
  if [ ! -d "$STATE_DIR" ] || [ ! -f "$STATE" ]; then
    printf 'BRANCH=%s\nCR_LOOP_TIER=%s\nRISK_PROMPT_ROUND=%s\nSTATE_STATUS=uninitialized\nPENDING_TX=0\nROUNDS_IN_CYCLE=0/%s\nCYCLES_IN_BRANCH=0/%s\nCYCLES_STARTED=0\nCYCLES_COMPLETED=0\nMAX_CYCLES=%s\nMAX_CYCLES_REACHED=0\nDIRTY_SINCE_STEP_BACK=0/%s\nSTEP_BACKS_DONE=0/%s\nMAX_CLASS_REOPENS=%s\n' \
      "$BRANCH" "$CR_TIER" "$RISK_PROMPT_ROUND" "$MAX_ROUNDS" "$MAX_CYCLES" "$MAX_CYCLES" "$ROUND_CAP" "$MAX_STEP_BACKS" "$MAX_CLASS_REOPENS"
    printf 'RISK_ACCEPTABLE=0\nRISK_CLASSES=\nRISK_FP=\nRISK_STALE_REASON=no state initialized for branch\nP1_APPEAL_ELIGIBLE=0\nP1_APPEAL_CLASSES=\nP1_APPEAL_FP=\nDIAGNOSIS=uninitialized\nRECOMMENDED_EXITS=run-init-and-review\n'
    return 0
  fi
  validate_branch_ownership
  if [ -e "$STATE_DIR/pending.tx" ] || [ -L "$STATE_DIR/pending.tx" ]; then
    branch_cycle_counts
    printf 'BRANCH=%s\nCR_LOOP_TIER=%s\nRISK_PROMPT_ROUND=%s\nSTATE_STATUS=pending-tx-recovery-needed\nPENDING_TX=1\nROUNDS_IN_CYCLE=%s/%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\nMAX_CYCLES=%s\nMAX_CYCLES_REACHED=0\nDIRTY_SINCE_STEP_BACK=%s/%s\nSTEP_BACKS_DONE=%s/%s\nMAX_CLASS_REOPENS=%s\n' \
      "$BRANCH" "$CR_TIER" "$RISK_PROMPT_ROUND" "$(snum rounds_in_cycle)" "$MAX_ROUNDS" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED" "$MAX_CYCLES" "$(snum dirty_since_step_back)" "$ROUND_CAP" "$(snum step_backs_done)" "$MAX_STEP_BACKS" "$MAX_CLASS_REOPENS"
    printf 'RISK_ACCEPTABLE=0\nRISK_CLASSES=\nRISK_FP=\nRISK_STALE_REASON=pending.tx exists — run a locked state command (e.g. init/next) to recover before accept-risk\nP1_APPEAL_ELIGIBLE=0\nP1_APPEAL_CLASSES=\nP1_APPEAL_FP=\nDIAGNOSIS=pending-tx-recovery-needed\nRECOMMENDED_EXITS=recover-pending-tx-via-init | human-takeover\n'
    return 0
  fi

  inspect_active_round
  head=$(git rev-parse HEAD) || die "diagnose: cannot resolve HEAD"
  ric=$(snum rounds_in_cycle); dsb=$(snum dirty_since_step_back); sbd=$(snum step_backs_done)
  cs_diag=$(effective_persisted_streak "$head" "$base_sha")
  eval_cycle_budget "$head" "$base_sha" "$cs_diag" ""
  rb=""
  if [ "$MAX_CLASS_REOPENS" -gt 0 ]; then
    rb=$(compute_reopen_breached "$LEDGER" "$MAX_CLASS_REOPENS" "$SKIP_P3")
  fi
  cycle_breaker_hit=0
  if [ "$cs_diag" -eq 0 ]; then
    if [ "$MAX_ROUNDS" -gt 0 ] && [ "$ric" -ge "$MAX_ROUNDS" ]; then
      cycle_breaker_hit=1
    elif [ "$ROUND_CAP" -gt 0 ] && { [ "$dsb" -ge "$ROUND_CAP" ] || [ -n "$rb" ]; }; then
      if [ "$sbd" -ge "$MAX_STEP_BACKS" ] || { [ "$MAX_ROUNDS" -gt 0 ] && [ "$(( ric + 1 ))" -ge "$MAX_ROUNDS" ]; }; then
        cycle_breaker_hit=1
      fi
    fi
  fi
  max_cycles_hit=0
  if [ "$CB_BLOCKS_ORDINARY" -eq 1 ]; then
    max_cycles_hit=1
  elif [ "$MAX_CYCLES" -gt 0 ] && [ "$CB_CONV_RECORDED" -eq 0 ] && [ "$CB_POST_REBASE_READY" -eq 0 ] && [ "$CB_POST_REBASE_RETRY" -eq 0 ] && [ "$CYCLES_USED" -ge "$MAX_CYCLES" ] && [ "$cycle_breaker_hit" -eq 1 ]; then
    max_cycles_hit=1
  fi
  risk_ok=0; risk_fp=""; risk_cls=""; risk_stale=""
  if validate_risk_pending_state "$head" "$base_sha"; then
    risk_ok=1
    risk_fp=$(sget risk_pending_fp)
    risk_cls=$(sget risk_pending_classes)
  else
    risk_stale="$RISK_VALID_ERR"
  fi
  p1a_ok=0; p1a_fp=""; p1a_cls=""; p1a_stale=""
  if validate_p1_appeal_pending_state "$head" "$base_sha"; then
    p1a_ok=1
    p1a_fp=$(sget p1_appeal_pending_fp)
    p1a_cls=$(sget p1_appeal_pending_classes)
  elif [ -n "$(sget p1_appeal_pending_fp)" ]; then
    p1a_stale="$P1_APPEAL_VALID_ERR"
  fi
  risk_exit_ok=0
  if [ "$risk_ok" -eq 1 ]; then
    if [ "$CB_OVER_BUDGET" -eq 0 ] || { [ "$(sget risk_pending_purpose)" = "post-rebase-confirmation" ] && [ -n "$(sget risk_pending_prev_bch)" ]; }; then
      risk_exit_ok=1
    fi
  fi
  p1a_exit_ok=0
  if [ "$p1a_ok" -eq 1 ] && [ "$CB_OVER_BUDGET" -eq 0 ]; then
    p1a_exit_ok=1
  fi
  disp_fp=""; disp_cls=""
  if validate_dispute_pending_state "$head" "$base_sha"; then
    disp_fp=$(sget dispute_pending_fp)
    disp_cls=$(sget dispute_pending_classes)
  fi
  printf 'BRANCH=%s\nCR_LOOP_TIER=%s\nRISK_PROMPT_ROUND=%s\nSTATE_STATUS=ok\nPENDING_TX=0\nROUNDS_IN_CYCLE=%s/%s\nCYCLES_IN_BRANCH=%s/%s\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\nMAX_CYCLES=%s\nMAX_CYCLES_REACHED=%s\nDIRTY_SINCE_STEP_BACK=%s/%s\nSTEP_BACKS_DONE=%s/%s\nMAX_CLASS_REOPENS=%s\n' \
    "$BRANCH" "$CR_TIER" "$RISK_PROMPT_ROUND" "$ric" "$MAX_ROUNDS" "$CYCLES_USED" "$MAX_CYCLES" "$C_STARTED" "$C_COMPLETED" "$MAX_CYCLES" "$max_cycles_hit" "$dsb" "$ROUND_CAP" "$sbd" "$MAX_STEP_BACKS" "$MAX_CLASS_REOPENS"
  [ -n "$disp_fp" ] && printf 'DISPUTE_FP=%s\nDISPUTE_CLASSES=%s\n' "$disp_fp" "$disp_cls"
  perl -e '
    use strict; use warnings;
    my ($ledger, $max_reopens, $skip_p3, $rb, $risk_ok, $risk_fp, $risk_cls, $risk_stale, $p1a_ok, $p1a_fp, $p1a_cls, $p1a_stale, $max_cycles_hit, $risk_exit_ok, $p1a_exit_ok) = @ARGV;
    my @lines;
    if (open(my $fh, "<:encoding(UTF-8)", $ledger)) {
      @lines = <$fh>;
      close $fh;
    }
    my $start = 0;
    for (my $i = 0; $i < @lines; $i++) {
      $start = $i + 1 if $lines[$i] =~ /^## Converged\b/;
    }
    my ($logged, $clean, $pending_human, $dirty, $p01, $p2only, $conf_new_p2) = (0, 0, 0, 0, 0, 0, 0);
    my ($lat_rnd, $lat_purpose, $lat_verdict, $lat_p0, $lat_p1, $lat_p2, $lat_p3) = ("", "", "", 0, 0, 0, 0);
    my %reopens_cycle;
    my @nh_rounds;
    my ($in_round, $cur_purpose, $cur_verdict, $cur_p0, $cur_p1, $cur_p2, $cur_p3, $cur_has_blocking_reopen, $cur_nh_fp)
      = (0, "", "", 0, 0, 0, 0, 0, "");
    my %round_seen;
    my $flush_round = sub {
      return unless $in_round;
      if ($cur_verdict eq "dirty" && $cur_p0 == 0 && $cur_p1 == 0 && $cur_p2 > 0 && !$cur_has_blocking_reopen
          && ($cur_purpose eq "confirmation-full" || $cur_purpose eq "post-rebase-confirmation")) {
        $conf_new_p2++;
      }
      if ($cur_verdict eq "needs-human") {
        push @nh_rounds, { fp => $cur_nh_fp, acked => 0 };
      }
      $in_round = 0;
    };
    for (my $i = $start; $i < @lines; $i++) {
      my $l = $lines[$i];
      if ($l =~ /^## Round (\d+) (?:\x{2014}|--?) ([a-z-]+) \(([^)]+)\) (?:\x{2014}|--?) [0-9a-f]+ (?:\x{2014}|--?) ([a-z0-9-]+) \(P0(?:\x{00d7}|x)(\d+) P1(?:\x{00d7}|x)(\d+) P2(?:\x{00d7}|x)(\d+) P3(?:\x{00d7}|x)(\d+)\)/) {
        $flush_round->();
        $logged++;
        $in_round = 1; %round_seen = (); $cur_has_blocking_reopen = 0; $cur_nh_fp = "";
        my ($rn, $mode, $purp, $verd, $c0, $c1, $c2, $c3) = ($1, $2, $3, $4, int($5), int($6), int($7), int($8));
        ($cur_purpose, $cur_verdict, $cur_p0, $cur_p1, $cur_p2, $cur_p3) = ($purp, $verd, $c0, $c1, $c2, $c3);
        ($lat_rnd, $lat_purpose, $lat_verdict, $lat_p0, $lat_p1, $lat_p2, $lat_p3) = ($rn, $purp, $verd, $c0, $c1, $c2, $c3);
        if ($verd eq "dirty") {
          $dirty++;
          if ($c0 > 0 || $c1 > 0) { $p01++; }
          else { $p2only++; }
        } elsif ($verd eq "clean" || $verd eq "p3-only") {
          $clean++;
        }
      } elsif ($l =~ /^## /) {
        $flush_round->();
      } elsif ($in_round && $l =~ /^### (C\d+)\s+\(reopened\)\s+\[(P[0-3])\]/) {
        next if $skip_p3 eq "1" && $2 eq "P3";
        $cur_has_blocking_reopen = 1;
        $reopens_cycle{$1}++ if $cur_purpose ne "post-rebase-confirmation" && !$round_seen{$1}++;
      } elsif ($in_round && $l =~ /^#### Rule-file edits awaiting a person \(fingerprint ([0-9a-f]+)\)/) {
        $cur_nh_fp = $1;
      } elsif ($l =~ /^- note .*?: rule-file edits approved by (?:a person|standing rule SR-[0-9a-f]+ audit SA-[0-9a-f]+) \(fingerprint ([0-9a-f]+)\)/) {
        my $ack_fp = $1;
        $flush_round->();
        for my $nr (@nh_rounds) {
          if (!$nr->{acked} && length($nr->{fp}) && $nr->{fp} eq $ack_fp) {
            $nr->{acked} = 1;
          }
        }
      }
    }
    $flush_round->();
    for my $nr (@nh_rounds) {
      if ($nr->{acked}) { $clean++; }
      else { $pending_human++; }
    }

    my @top = map { "$_($reopens_cycle{$_})" }
      sort {
        $reopens_cycle{$b} <=> $reopens_cycle{$a}
          || do { my ($a1)=($a=~/(\d+)/); my ($b1)=($b=~/(\d+)/); $a1 <=> $b1 }
      } keys %reopens_cycle;
    my $thresh = ($max_reopens > 0) ? $max_reopens : 2;
    my $has_heavy_reopen = (length($rb) > 0) || (grep { $reopens_cycle{$_} >= $thresh } keys %reopens_cycle);

    my $diag = "mixed";
    if ($dirty == 0 || ($logged <= 2 && !$has_heavy_reopen && $conf_new_p2 == 0)) {
      $diag = "healthy";
    } elsif ($has_heavy_reopen) {
      $diag = "whack-a-mole-reopens";
    } elsif (($p2only >= 2 || $conf_new_p2 >= 1) && $lat_p0 == 0 && $lat_p1 == 0) {
      $diag = "late-p2-zeno-loop";
    } elsif ($p01 >= 3) {
      $diag = "oversized-diff-p1-churn";
    }

    my $exits = $risk_exit_ok
      ? "accept-risk-4r (P0=0, P1=0) | structural-redesign-or-split-pr | human-takeover"
      : ($p1a_exit_ok
          ? "p1-downgrade-appeal-4r (P0=0, rounds_in_cycle>=3, user-confirmed only) | structural-redesign-or-split-pr | human-takeover"
          : "structural-redesign-or-split-pr | human-takeover");

    my $underlying_diag = "";
    if ($max_cycles_hit) {
      $underlying_diag = $diag;
      $diag = "max-cycles-reached";
      if ($risk_exit_ok) {
        $exits = "accept-risk-4r (P0=0, P1=0) | split-pr | human-takeover (no 3rd cycle)";
      } elsif ($p1a_exit_ok) {
        $exits = "p1-downgrade-appeal-4r (P0=0, rounds_in_cycle>=3, user-confirmed only) | split-pr | human-takeover (no 3rd cycle)";
      } else {
        $exits = "split-pr | human-takeover (no 3rd cycle)";
      }
    }

    print "CYCLE_ROUNDS_LOGGED=$logged\n";
    print "CLEAN_ROUNDS=$clean\n";
    print "PENDING_HUMAN_ROUNDS=$pending_human\n";
    print "DIRTY_ROUNDS=$dirty\n";
    print "P0_P1_ROUNDS=$p01\n";
    print "P2_ONLY_ROUNDS=$p2only\n";
    print "CONFIRMATION_NEW_P2_ROUNDS=$conf_new_p2\n";
    print "TOP_REOPENED_CLASSES=" . join(",", @top) . "\n";
    print "REOPEN_BREACHED=$rb\n";
    print "LATEST_ROUND=$lat_rnd\n";
    print "LATEST_PURPOSE=$lat_purpose\n";
    print "LATEST_VERDICT=$lat_verdict\n";
    print "LATEST_P0=$lat_p0\nLATEST_P1=$lat_p1\nLATEST_P2=$lat_p2\nLATEST_P3=$lat_p3\n";
    print "RISK_ACCEPTABLE=$risk_ok\n";
    print "RISK_CLASSES=$risk_cls\n";
    print "RISK_FP=$risk_fp\n";
    print "RISK_STALE_REASON=$risk_stale\n" if !$risk_ok && length($risk_stale);
    print "P1_APPEAL_ELIGIBLE=$p1a_ok\n";
    print "P1_APPEAL_CLASSES=$p1a_cls\n";
    print "P1_APPEAL_FP=$p1a_fp\n";
    print "P1_APPEAL_STALE_REASON=$p1a_stale\n" if !$p1a_ok && length($p1a_stale);
    print "UNDERLYING_DIAGNOSIS=$underlying_diag\n" if length($underlying_diag);
    print "DIAGNOSIS=$diag\n";
    print "RECOMMENDED_EXITS=$exits\n";
  ' -- "$LEDGER" "$MAX_CLASS_REOPENS" "$SKIP_P3" "$rb" "$risk_ok" "$risk_fp" "$risk_cls" "$risk_stale" "$p1a_ok" "$p1a_fp" "$p1a_cls" "$p1a_stale" "$max_cycles_hit" "$risk_exit_ok" "$p1a_exit_ok"
}

cmd_release_state() {
  resolve_paths; ensure_state
  action="${1:-get}"; [ $# -gt 0 ] && shift
  case "$action" in
    get)
      resolve_knobs ""
      read_convergence
      printf 'PRE_REBASE_HEAD=%s\nPINNED_REMOTE_HEAD_SHA=%s\nTARGET_BASE_SHA=%s\nREBASED_IN_8_0=%s\nCONVERGED_HEAD=%s\nCONVERGED_BASE_SHA=%s\n' \
        "$(sget rel_pre_rebase_head)" "$(sget rel_pinned_remote_head_sha)" "$(sget rel_target_base_sha)" "$(snum rel_rebased_in_8_0)" \
        "$conv_head" "$conv_base"
      ;;
    set)
      [ $# -gt 0 ] || die "release-state set: at least one KEY=VAL required"
      for kv in "$@"; do
        k="${kv%%=*}"
        v="${kv#*=}"
        case "$k" in
          rel_pre_rebase_head|rel_pinned_remote_head_sha|rel_target_base_sha) ;;
          rel_rebased_in_8_0)
            case "$v" in 0|1) ;; *) die "release-state set: rel_rebased_in_8_0 must be 0 or 1" ;; esac
            ;;
          *) die "release-state set: disallowed key '$k'" ;;
        esac
      done
      [ ! -L "$STATE" ] && [ ! -d "$STATE" ] || die "release-state set: invalid state target $STATE"
      stmp="$STATE.tmp.$$"
      build_state_file "$stmp" "$@"
      mv "$stmp" "$STATE" || { rm -f "$stmp"; die "release-state set failed"; }
      printf 'RELEASE_STATE_UPDATED\n'
      ;;
    clear)
      stmp="$STATE.tmp.$$"
      build_state_file "$stmp" "rel_pre_rebase_head=" "rel_pinned_remote_head_sha=" "rel_target_base_sha=" "rel_rebased_in_8_0=0"
      mv "$stmp" "$STATE" || { rm -f "$stmp"; die "release-state clear failed"; }
      printf 'RELEASE_STATE_CLEARED\n'
      ;;
    *) die "release-state: expected get | set | clear" ;;
  esac
}

cmd_note() {
  resolve_paths; ensure_state
  [ $# -gt 0 ] || die "note: text required"
  ltmp="$LEDGER.tmp.$$"
  { cat "$LEDGER"; printf -- '- note %s @%s: %s\n' "$(now_utc)" "$(git rev-parse --short HEAD)" "$*"; } > "$ltmp" \
    && mv "$ltmp" "$LEDGER" || { rm -f "$ltmp"; die "cannot update ledger"; }
  printf 'NOTED\n'
}

cmd_add() {
  resolve_paths; ensure_state
  sev="${1:-}"; title="${2:-}"; detail="${3:-}"
  case "$sev" in P0|P1|P2|P3) ;; *) die "add: severity must be P0..P3" ;; esac
  [ -n "$title" ] || die "add: title required"
  id="C$(snum next_class_id)"; new_nxt=$(( $(snum next_class_id) + 1 ))
  tx_dir="$STATE_DIR/tx-add.$$"; mkdir -p "$tx_dir" || die "cannot create $tx_dir"
  {
    cat "$LEDGER"
    printf '\n## External finding — %s @%s\n### %s [%s] %s\n' "$(now_utc)" "$(git rev-parse --short HEAD)" "$id" "$sev" "$title"
    if [ -n "$detail" ]; then printf '  %s\n' "$detail"; fi
  } > "$tx_dir/ledger.full" || { rm -rf "$tx_dir"; die "cannot prepare add ledger"; }
  build_state_file "$tx_dir/state.full" "next_class_id=$new_nxt"
  commit_tx "$tx_dir" add
  rm -rf "$tx_dir"
  printf 'ID=%s\n' "$id"
}

cmd_reset() {
  resolve_paths
  ack_split=0; reason_arg=""; reason_passed=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --ack-split-or-redesign) ack_split=1; shift ;;
      --reason) [ $# -ge 2 ] || die "reset: --reason requires a value"; reason_arg="$2"; reason_passed=1; shift 2 ;;
      *) die "reset: unknown arg '$1'" ;;
    esac
  done
  if [ "$reason_passed" -eq 1 ] && [ "$ack_split" -eq 0 ]; then
    die "reset: --reason requires --ack-split-or-redesign"
  fi
  reason_clean=""
  if [ "$ack_split" -eq 1 ]; then
    reason_clean=$(printf '%s' "$reason_arg" | tr '\r\n' '  ' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    [ -n "$reason_clean" ] || die "reset: --ack-split-or-redesign requires a non-empty --reason describing the PR split or structural redesign"
  fi
  recover_staged_reset
  [ -d "$STATE_DIR" ] || { printf 'NOTHING_TO_RESET\n'; return 0; }
  validate_branch_ownership
  recover_pending_tx
  inspect_active_round recover
  ar="$ACTIVE_ROUND"
  if [ -n "$ar" ]; then
    die "an active round is open ($ar) — cancel-round first"
  fi
  branch_cycle_counts
  prev_cs="$C_STARTED"
  prev_cc="$C_COMPLETED"
  prev_resets=$(snum cycle_resets_acked)
  need_seed=0
  if [ "$ack_split" -eq 1 ] || [ "$prev_cs" -gt 0 ] || [ "$prev_cc" -gt 0 ] || [ "$prev_resets" -gt 0 ]; then
    need_seed=1
  else
    for _bsk in $BRANCH_SCOPED_KEYS; do
      case "$_bsk" in cycles_started|cycles_completed|cycle_resets_acked) continue ;; esac
      _bsv=$(sget "$_bsk")
      if [ -n "$_bsv" ] && [ "$_bsv" != "0" ]; then
        need_seed=1
        break
      fi
    done
  fi

  dest_base="$STATE_DIR.archived-$(date -u +%Y%m%dT%H%M%SZ)"
  dest="$dest_base"
  _ri=1
  while [ -e "$dest" ]; do
    dest="${dest_base}-${_ri}"
    _ri=$(( _ri + 1 ))
  done
  dest_name=$(basename "$dest")
  short_h=$(git rev-parse --short HEAD 2>/dev/null || printf 'unknown')
  ts_now=$(now_utc)

  if [ "$need_seed" -eq 1 ]; then
    staged="$STATE_DIR.reset-staged"
    rm -rf "$staged" || die "reset: cannot clear stale staging dir $staged"
    mkdir -p "$staged/rounds" || { rm -rf "$staged"; die "reset: cannot create staging dir $staged"; }
    if [ "$ack_split" -eq 1 ]; then
      write_fresh_state_template "$staged/state" "$ts_now" 0 0 "$(( prev_resets + 1 ))" \
        || { rm -rf "$staged"; die "reset: failed staging state file"; }
      printf 'reset_pending_init=1\n' >> "$staged/state" \
        || { rm -rf "$staged"; die "reset: failed staging state file"; }
    else
      write_fresh_state_template "$staged/state" "$ts_now" "$prev_cs" "$prev_cc" "$prev_resets" \
        || { rm -rf "$staged"; die "reset: failed staging state file"; }
      _prev_esc=$(snum routine_escalated)
      for _bsk in $BRANCH_SCOPED_KEYS; do
        case "$_bsk" in cycles_started|cycles_completed|cycle_resets_acked) continue ;; esac
        _bsv=$(sget "$_bsk")
        if [ "$_prev_esc" -eq 1 ]; then
          case "$_bsk" in
            routine_review) _bsv=0 ;;
            routine_escalated) _bsv=1 ;;
            cr_loop_tier) _bsv=high-risk ;;
          esac
        fi
        if [ -n "$_bsv" ]; then
          printf '%s=%s\n' "$_bsk" "$_bsv" >> "$staged/state" \
            || { rm -rf "$staged"; die "reset: failed staging state key $_bsk"; }
        fi
      done
    fi
    {
      printf '# t3-cr-loop findings ledger — %s\n\n' "$BRANCH"
      printf 'Append-only. Class ids (C1, C2, ...) are stable for this branch. Reviewers must not\n'
      printf 're-report a class listed here; a reopened class cites its id ("[C3] ...").\n'
      printf 'Author notes mark classes fixed / deferred / accepted / wontfix / codified.\n'
      if [ "$ack_split" -eq 1 ]; then
        printf -- '- note %s @%s: cycle-budget-reset (--ack-split-or-redesign; prior cycles_started=%s, cycles_completed=%s; archived %s) — %s\n' \
          "$ts_now" "$short_h" "$prev_cs" "$prev_cc" "$dest_name" "$reason_clean"
      else
        printf -- '- note %s @%s: state-reset (archived %s; branch cycle history preserved: cycles_started=%s, cycles_completed=%s)\n' \
          "$ts_now" "$short_h" "$dest_name" "$prev_cs" "$prev_cc"
      fi
    } > "$staged/ledger.md" || { rm -rf "$staged"; die "reset: failed staging ledger file"; }

    mv "$STATE_DIR" "$dest" || { rm -rf "$staged"; die "cannot archive $STATE_DIR"; }
    mv "$staged" "$STATE_DIR" || die "reset: archived to $dest; staged state at $staged will auto-recover on next command"

    if [ "$ack_split" -eq 1 ]; then
      printf 'ARCHIVED=%s\nCYCLES_RESET_ACKED=1\nPRIOR_CYCLES_STARTED=%s\nPRIOR_CYCLES_COMPLETED=%s\nCYCLES_STARTED=0\nCYCLES_COMPLETED=0\n' \
        "$dest" "$prev_cs" "$prev_cc"
    else
      printf 'ARCHIVED=%s\nCYCLE_HISTORY_PRESERVED=1\nCYCLES_STARTED=%s\nCYCLES_COMPLETED=%s\n' \
        "$dest" "$prev_cs" "$prev_cc"
    fi
  else
    mv "$STATE_DIR" "$dest" || die "cannot archive $STATE_DIR"
    printf 'ARCHIVED=%s\n' "$dest"
  fi
}

cmd_tree_clean() {
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not inside a git work tree"
  all=$(git status --porcelain --untracked-files=all 2>/dev/null) || {
    printf 'TREE=error\n'
    git status --porcelain --untracked-files=all 2>&1 >/dev/null | sed 's/^/ERROR| /'
    exit 2
  }
  rest=$(printf '%s\n' "$all" | grep -vE '^\?\? \.cr-loop-handoff-round-[0-9]+\.md$' | grep -v '^$')
  ignored=$(printf '%s\n' "$all" | grep -cE '^\?\? \.cr-loop-handoff-round-[0-9]+\.md$')
  if [ -n "$rest" ]; then
    printf 'TREE=dirty\nIGNORED_HANDOFFS=%s\n' "$ignored"
    printf '%s\n' "$rest" | sed 's/^/DIRTY| /'
    exit 1
  fi
  printf 'TREE=clean\nIGNORED_HANDOFFS=%s\n' "$ignored"
}

cmd_verify_final_gate() {
  base_arg=""; exp_head=""; ign_arg=""; req_ver=0; allow_sup=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --base) [ $# -ge 2 ] || die "verify-final-gate: --base requires a value"; base_arg="$2"; shift 2 ;;
      --head) [ $# -ge 2 ] || die "verify-final-gate: --head requires a value"; exp_head="$2"; shift 2 ;;
      --require-verified) req_ver=1; shift ;;
      --allow-superseded-run) allow_sup=1; shift ;;
      --ignore-project-config) ign_arg=1; shift ;;
      --use-project-config) ign_arg=0; shift ;;
      *) die "verify-final-gate: unknown arg $1" ;;
    esac
  done
  [ -n "$base_arg" ] || die "verify-final-gate: --base <ref> is required"
  [ "$req_ver$allow_sup" != "11" ] || die "verify-final-gate: --allow-superseded-run cannot be combined with --require-verified"
  resolve_paths
  head=$(git rev-parse --verify --quiet HEAD) || die "verify-final-gate: cannot resolve HEAD"
  base_sha=$(git rev-parse --verify --quiet "$base_arg^{commit}") || die "verify-final-gate: --base '$base_arg' does not resolve"

  # 1. Working tree must be clean (ignoring only untracked root handoff files; never refresh .git/index)
  all=$(git --no-optional-locks status --porcelain --untracked-files=all --ignore-submodules=none 2>/dev/null) || die "verify-final-gate: git status failed"
  rest=$(printf '%s\n' "$all" | grep -vE '^\?\? \.cr-loop-handoff-round-[0-9]+\.md$' | grep -v '^$')
  if [ -n "$rest" ]; then
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=dirty\nREASON=working tree is not clean\n' "$head" "$base_sha"
    printf '%s\n' "$rest" | sed 's/^/DIRTY| /'
    exit 1
  fi

  # 2. Optional pinned candidate HEAD check
  if [ -n "$exp_head" ] && [ "$head" != "$exp_head" ]; then
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nREASON=HEAD drifted from expected candidate (%s != %s)\n' "$head" "$base_sha" "$head" "$exp_head"
    exit 1
  fi

  # 3. Recorded convergence proof for exact HEAD + base_sha + SKIP_P3 (pure read-only)
  if [ "${T3_CR_UNINIT_FAST_PATH:-0}" = "1" ] || [ ! -f "$STATE" ]; then
    if [ -d "$STATE_DIR.reset-staged" ] && [ ! -L "$STATE_DIR.reset-staged" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=0\nREASON=pending staged reset recovery needed (run next/init first)\n' "$head" "$base_sha"
      exit 1
    fi
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=0\nREASON=branch review state not initialized\n' "$head" "$base_sha"
    exit 1
  fi
  validate_branch_ownership
  if [ -f "$STATE_DIR/pending.tx" ]; then
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=0\nREASON=pending transaction recovery needed (run next/init first)\n' "$head" "$base_sha"
    exit 1
  fi
  resolve_knobs "$ign_arg"
  inspect_active_round
  if [ -n "$ROUND_BLOCKER" ]; then
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=0\nREASON=%s\n' "$head" "$base_sha" "$ROUND_BLOCKER"
    exit 1
  fi
  read_convergence
  conv_ok=0; post_reb=0
  if [ -n "$bch" ] && [ "$bch" = "$head" ] && [ "$bcb" = "$base_sha" ]; then
    conv_ok=1
  elif [ -n "$bch" ] && [ -n "$prh" ] && [ "$prh" = "$head" ] && [ "$prb" = "$base_sha" ]; then
    conv_ok=1; post_reb=1
  fi
  if [ "$conv_ok" -ne 1 ]; then
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=0\nREASON=no recorded convergence matches current HEAD/base/SKIP_P3%s (run mark-converged or return to Step 3)\n' "$head" "$base_sha" "${CONV_ERR:+: $CONV_ERR}"
    exit 1
  fi

  # 4. Range-scoped git diff --check on reviewed commits ($base_sha...$head), immune to diff.relative=true
  dc_out=$(git diff --no-relative --check "$base_sha...$head" -- 2>&1); dc_rc=$?
  if [ "$dc_rc" -ne 0 ]; then
    printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nDIFF_CHECK=failed\nREASON=git diff --check failed on reviewed range %s...%s\n' "$head" "$base_sha" "$base_sha" "$head"
    printf '%s\n' "$dc_out" | head -n 40 | sed 's/^/DIFF_CHECK| /'
    exit 1
  fi

  # 5. If a worktree-private t3-workflow-state.json exists, fail closed when a prior final-gate test failure lacks root-cause diagnosis or diagnosed a code defect on current HEAD.
  wf_gdir=$(git rev-parse --git-dir 2>/dev/null || true)
  case "$wf_gdir" in /*) ;; '') ;; *) wf_gdir="$(pwd -P)/$wf_gdir" ;; esac
  wf_state_file=""
  [ -n "$wf_gdir" ] && [ -f "$wf_gdir/t3-workflow-state.json" ] && [ ! -L "$wf_gdir/t3-workflow-state.json" ] && wf_state_file="$wf_gdir/t3-workflow-state.json"
  if [ -n "$wf_state_file" ]; then
    wf_tg_block=$(perl -MJSON::PP -e '
      open(my $fh, "<:raw", $ARGV[0]) or exit 0;
      local $/; my $raw = <$fh>; close $fh;
      my $j = eval { JSON::PP->new->utf8->decode($raw) };
      exit 0 unless ref($j) eq "HASH" && ref($j->{testGate}) eq "HASH";
      my $tg = $j->{testGate};
      if (defined(my $run = $tg->{activeRun})) {
        # Only the start of a new gate may pass over the run of another commit. The gate then ends that run.
        my ($id, $sha) = ref($run) eq "HASH" ? ($run->{runId} // "", $run->{headSha} // "") : ("", "");
        if ($ARGV[3] ne "1" || $id !~ /\A[A-Za-z0-9._:-]+\z/ || $sha !~ /\A[0-9a-f]{40,64}\z/ || $sha eq $ARGV[1]) {
          print "ACTIVE_RUN\n"; exit 0;
        }
        print "SUPERSEDED_RUN=$id\n";
      }
      if (defined $tg->{pendingFailureDiagnosis}) { print "PENDING\n"; exit 0; }
      my $fh_list = ref($tg->{failureHistory}) eq "ARRAY" ? $tg->{failureHistory} : [];
      my %TRANK = ("non-test" => 0, "focused" => 1, "task-full" => 2, "repo-wide" => 3);
      my $max_tier = sub {
        my ($a, $b) = @_;
        return (($TRANK{$b // ""} // 0) > ($TRANK{$a // ""} // 0)) ? $b : $a;
      };
      my $rev_of = sub {
        my ($r) = @_;
        return (defined $r->{gateRevision} && $r->{gateRevision} =~ /\A[0-9]+\z/) ? int($r->{gateRevision}) : undef;
      };
      my $fts_of = sub { my ($r) = @_; return $r->{diagnosedAt} // $r->{failedAt} // ""; };
      my $cmp_ord = sub {
        my ($r1, $i1, $r2, $i2) = @_;
        my ($v1, $v2) = ($rev_of->($r1), $rev_of->($r2));
        my ($h1, $h2) = (defined($v1) ? 1 : 0, defined($v2) ? 1 : 0);
        return ($h1 <=> $h2) || (($v1 // -1) <=> ($v2 // -1)) || ($fts_of->($r1) cmp $fts_of->($r2)) || ($i1 <=> $i2);
      };
      my (@inv, @real);
      for my $i (0 .. $#$fh_list) {
        my $item = $fh_list->[$i];
        next unless ref($item) eq "HASH" && ($item->{headSha} // "") eq $ARGV[1];
        my $cat = $item->{causeCategory} // "";
        if ($cat eq "focused-scope-gap" || $cat eq "cross-module-regression" || $cat eq "red-spec-mismatch") {
          print "CODE_DEFECT:$cat\n";
          exit 0;
        }
        if ($cat eq "invocation-error") { push @inv, [$i, $item]; }
        else { push @real, [$i, $item]; }
      }
      if ($ARGV[2] eq "1") {
        my $vr = ref($tg->{verifiedFullRuns}) eq "ARRAY" ? $tg->{verifiedFullRuns} : [];
        my @passes = grep { ref($_) eq "HASH" && ($_->{headSha} // "") eq $ARGV[1] } @$vr;
        # A build pass is no test. It satisfies only a failure that was recorded as a build.
        # policy/build_evidence.py of t3-workflow has the same rule, and both read the same test fixtures.
        my $br = ref($tg->{buildRuns}) eq "ARRAY" ? $tg->{buildRuns} : [];
        my @build_passes = grep { ref($_) eq "HASH" && ($_->{headSha} // "") eq $ARGV[1] } @$br;
        my $kind_of = sub { my ($r) = @_; return ($r->{evidenceKind} // "") eq "build" ? "build" : "verification"; };
        if (!@passes) {
          print "MISSING_VERIFIED_RUN\n";
          exit 0;
        }
        # By kind and source, because the correction of a build says nothing about a test.
        my %edges;
        for my $p (@inv) {
          my $src = $kind_of->($p->[1]) . ":" . ($p->[1]{commandHash} // "");
          push @{$edges{$src}}, $p;
        }
        for my $src (keys %edges) {
          @{$edges{$src}} = sort { $cmp_ord->($a->[1], $a->[0], $b->[1], $b->[0]) } @{$edges{$src}};
        }
        my @obs;
        for my $p (@inv) {
          my ($cur_i, $cur) = @$p;
          my $kind = $kind_of->($cur);
          my %vis;
          my $req_tier = $cur->{actualTier} // $cur->{tier} // "task-full";
          my $max_rev  = $rev_of->($cur);
          my $max_ts   = $fts_of->($cur);
          my $depth    = 0;
          while (1) {
            my $src = $cur->{commandHash} // "";
            my $tgt = $cur->{correctedCommandHash} // "";
            if (!length($tgt)) { print "INVOCATION_CHAIN_CYCLE\n"; exit 0; }
            if ($vis{$src} || $tgt eq $src) { print "INVOCATION_CHAIN_CYCLE\n"; exit 0; }
            $vis{$src} = 1;
            $depth++;
            if ($depth > 8) { print "INVOCATION_CHAIN_CYCLE\n"; exit 0; }
            $req_tier = $max_tier->($req_tier, $cur->{actualTier} // $cur->{tier} // "task-full");
            my $cr = $rev_of->($cur);
            $max_rev = $cr if defined($cr) && (!defined($max_rev) || $cr > $max_rev);
            my $ct = $fts_of->($cur);
            $max_ts = $ct if $ct gt $max_ts;
            my @nexts = grep { $cmp_ord->($_->[1], $_->[0], $cur, $cur_i) > 0 } @{$edges{"$kind:$tgt"} || []};
            if (!@nexts) {
              if ($vis{$tgt}) { print "INVOCATION_CHAIN_CYCLE\n"; exit 0; }
              push @obs, { suite => $tgt, kind => $kind, tier => $req_tier, rev => $max_rev, ts => $max_ts };
              last;
            }
            ($cur_i, $cur) = @{$nexts[-1]};
          }
        }
        for my $p (@real) {
          my $f = $p->[1];
          push @obs, {
            suite => ($f->{commandHash} // ""),
            kind  => $kind_of->($f),
            tier  => ($f->{actualTier} // $f->{tier} // "task-full"),
            rev   => $rev_of->($f),
            ts    => $fts_of->($f),
          };
        }
        my %merged_obs;
        for my $ob (@obs) {
          my $sk = $ob->{kind} . ":" . ($ob->{suite} // "");
          if (!exists $merged_obs{$sk}) {
            $merged_obs{$sk} = { %$ob };
          } else {
            my $cur = $merged_obs{$sk};
            $cur->{tier} = $max_tier->($cur->{tier}, $ob->{tier});
            if (defined($ob->{rev}) && (!defined($cur->{rev}) || $ob->{rev} > $cur->{rev})) {
              $cur->{rev} = $ob->{rev};
            }
            if (($ob->{ts} // "") gt ($cur->{ts} // "")) {
              $cur->{ts} = $ob->{ts};
            }
          }
        }
        for my $ob (values %merged_obs) {
          my $ok = 0;
          for my $pr (@passes, ($ob->{kind} eq "build" ? @build_passes : ())) {
            next unless ($pr->{commandHash} // "") eq $ob->{suite};
            my $pt = $pr->{actualTier} // $pr->{tier} // "task-full";
            next if ($TRANK{$pt} // 2) < ($TRANK{$ob->{tier}} // 2);
            my $prev = $rev_of->($pr);
            if (defined($prev) && defined($ob->{rev})) {
              $ok = 1 if $prev > $ob->{rev};
            } else {
              my $pts = $pr->{recordedAt} // "";
              $ok = 1 if length($pts) && $pts ge $ob->{ts};
            }
            last if $ok;
          }
          if (!$ok) {
            print "UNREVERIFIED_AFTER_FAILURE\n";
            exit 0;
          }
        }
      }
    ' -- "$wf_state_file" "$head" "$req_ver" "$allow_sup" 2>/dev/null || true)
    case "$wf_tg_block" in
      SUPERSEDED_RUN=*)
        printf '%s\n' "$wf_tg_block" | head -n 1
        wf_tg_block=$(printf '%s\n' "$wf_tg_block" | sed 1d) ;;
    esac
    if [ "$wf_tg_block" = "ACTIVE_RUN" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=final-gate test run still in progress (activeRun)\n' "$head" "$base_sha"
      exit 1
    elif [ "$wf_tg_block" = "PENDING" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=unresolved final test failure diagnosis required (run t3-test-gate.py record-failure-cause)\n' "$head" "$base_sha"
      exit 1
    elif [ "$wf_tg_block" = "MISSING_VERIFIED_RUN" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=no verified final-gate run recorded for current HEAD\n' "$head" "$base_sha"
      exit 1
    elif [ "$wf_tg_block" = "INVOCATION_CHAIN_CYCLE" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=INVOCATION_CHAIN_CYCLE in failureHistory on current HEAD\n' "$head" "$base_sha"
      exit 1
    elif [ "$wf_tg_block" = "UNREVERIFIED_AFTER_FAILURE" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=final-gate failure on current HEAD has not been re-verified after diagnosis\n' "$head" "$base_sha"
      exit 1
    elif [ -n "$wf_tg_block" ]; then
      printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=diagnosed final test code defect on current HEAD (%s) requires a new commit\n' "$head" "$base_sha" "$wf_tg_block"
      exit 1
    fi
  fi

  # 6. A worktree with a visual gate marker needs the answer of t3-workflow. Without an answer the gate stays closed.
  if [ -n "$wf_gdir" ] && { [ -e "$wf_gdir/t3-visual-gate.json" ] || [ -L "$wf_gdir/t3-visual-gate.json" ]; }; then
    vg_text=""
    for vg_cli in "$HERE/../../t3-workflow/scripts/t3-visual-gate.py" \
                  "${HOME:-}/.agents/skills/t3-branch-coordinator/../../scripts/t3-visual-gate.py"; do
      [ -f "$vg_cli" ] || continue
      vg_text=$(python3 -B "$vg_cli" check --text --phase publish --commit "$head" 9>&- 2>/dev/null </dev/null)
      break
    done
    case "$vg_text" in
      "visual gate pass:"*|"visual gate waived:"*|"visual gate not_required:"*) ;;
      *)
        case "$vg_text" in
          "visual gate "*) ;;
          *) vg_text="visual gate invalid: evaluator_unavailable; next: install the matching t3-workflow plugin beside t3-cr-loop" ;;
        esac
        printf 'FINAL_GATE_OK=0\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nCONVERGENCE_RECORDED=1\nREASON=%s\n' "$head" "$base_sha" "$vg_text"
        exit 1 ;;
    esac
  fi

  printf 'FINAL_GATE_OK=1\nHEAD=%s\nBASE_SHA=%s\nTREE=clean\nDIFF_CHECK=clean\nCONVERGENCE_RECORDED=1\nPOST_REBASE_CONFIRMED=%s\n' \
    "$head" "$base_sha" "$post_reb"
  if [ "$post_reb" -eq 1 ] && [ "$prr" = "fast-pass" ]; then
    printf 'POST_REBASE_FAST_PASS=1\n'
  fi
}

cmd_paths() { resolve_paths; validate_branch_ownership; printf 'STATE_DIR=%s\nLEDGER=%s\nSTATE=%s\n' "$STATE_DIR" "$LEDGER" "$STATE"; }

sub="${1:-}"
case "$sub" in
  init|set-scope-brief|next|prepare|claim-slot|record-dispatch|update-slot|record-result|round-summary|cancel-round|finish|ack-rules|downgrade-p1|accept-risk|adjudicate-scope|mark-converged|release-state|note|add|reset)
    if [ -z "${T3_CR_LOCK_HELD:-}" ]; then
      with_branch_lock "$@"
    else
      resolve_paths
      [ "${T3_CR_LOCK_PATH:-}" = "$STATE_DIR.lock" ] || die "branch switched while awaiting lock (held=${T3_CR_LOCK_PATH:-unset}, current=$STATE_DIR.lock)"
    fi ;;
  verify-final-gate)
    if [ -z "${T3_CR_LOCK_HELD:-}" ]; then
      resolve_paths
      if [ -d "$STATE_DIR" ] || [ -e "$STATE_DIR.lock" ]; then
        with_branch_lock "$@"
      else
        T3_CR_UNINIT_FAST_PATH=1
      fi
    else
      resolve_paths
      [ "${T3_CR_LOCK_PATH:-}" = "$STATE_DIR.lock" ] || die "branch switched while awaiting lock (held=${T3_CR_LOCK_PATH:-unset}, current=$STATE_DIR.lock)"
    fi ;;
esac
[ $# -gt 0 ] && shift
case "$sub" in
  config-path)               cmd_config_path "$@" ;;
  config-show)               cmd_config_show "$@" ;;
  config-set)                cmd_config_set "$@" ;;
  config-authorize-provider) cmd_config_authorize_provider "$@" ;;
  init)                      cmd_init "$@" ;;
  set-scope-brief)           cmd_set_scope_brief "$@" ;;
  next)                      cmd_next "$@" ;;
  prepare)                   cmd_prepare "$@" ;;
  claim-slot)                cmd_claim_slot "$@" ;;
  record-dispatch)           cmd_record_dispatch "$@" ;;
  update-slot)               cmd_update_slot "$@" ;;
  record-result)             cmd_record_result "$@" ;;
  round-summary)             cmd_round_summary "$@" ;;
  contribution-id)           cmd_contribution_id "$@" ;;
  cancel-round)              cmd_cancel_round "$@" ;;
  finish)                    cmd_finish "$@" ;;
  ack-rules|downgrade-p1|accept-risk|adjudicate-scope) run_ruling "$sub" "$@" ;;
  post-rebase-check)         cmd_post_rebase_check "$@" ;;
  mark-converged)            cmd_mark_converged "$@" ;;
  verify-final-gate)         cmd_verify_final_gate "$@" ;;
  diagnose)                  cmd_diagnose "$@" ;;
  release-state)             cmd_release_state "$@" ;;
  note)                      cmd_note "$@" ;;
  add)                       cmd_add "$@" ;;
  reset)                     cmd_reset "$@" ;;
  paths)                     cmd_paths "$@" ;;
  tree-clean)                cmd_tree_clean "$@" ;;
  ''|-h|--help|help)         sed -n '2,34p' "$0" | sed 's/^# \{0,1\}//' ;;
  *)                         die "unknown subcommand '$sub' (try --help)" ;;
esac
