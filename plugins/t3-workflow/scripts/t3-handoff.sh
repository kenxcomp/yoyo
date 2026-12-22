#!/usr/bin/env bash
# t3-handoff.sh — deterministic design/plan handoff packager and T3 Code CLI
# dispatcher for external local agents (Claude Desktop Code/Cowork, Claude Code,
# Codex, etc.) handing finalized artifacts into $t3-branch-coordinator
# (t3-workflow).
#
# Subcommands:
#   probe [--project PATH_OR_ID] [--base-dir DIR]
#   list-coordinators --project PATH_OR_ID [--target-branch BRANCH] [--stream STREAM] [--base-dir DIR]
#   package --slug SLUG [--out-root DIR] [--copy-file PATH]... [--summary TEXT | --summary-file FILE]
#   dispatch --project PATH_OR_ID [options]
#     --target-branch BRANCH       Target release/feature branch for coordinator routing
#     --stream STREAM              Optional logical stream/version slug on --target-branch (e.g. v1.6.0)
#     --thread-id ID               Explicit existing threadId to send to (forces send mode)
#     --new-thread                 Force creating a new top-level coordinator thread
#     --title TEXT                 Thread title when starting a new thread
#     --source NAME                Handoff origin label (default: "Claude App")
#     --ui-sign-off MODE           completed | pending | none (default: none)
#     --artifact PATH              Existing finalized artifact path (repeatable)
#     --copy-artifact PATH         Copy artifact into ~/.t3/scratch/handoffs/<ts>-<slug>/ (repeatable)
#     --slug SLUG                  Slug for handoff bundle directory (used with --copy-artifact)
#     --out-root DIR               Override handoff bundle root (default: ~/.t3/scratch/handoffs)
#     --summary TEXT               Product/design summary text
#     --summary-file FILE          Read summary text from file
#     --decisions TEXT             Confirmed product/UX decisions
#     --non-goals TEXT             Explicit non-goals
#     --provider ID                Provider for new thread (overrides HANDOFF settings)
#     --model SLUG                 Model for new thread (overrides HANDOFF settings)
#     --option KEY=VAL             Model option (repeatable; default thought_level=high for default model)
#     --worktree REF               Optional git ref for new thread worktree
#     --branch NAME                Optional branch name for new thread worktree
#     --base-dir DIR               Optional T3 Code --base-dir (T3CODE_HOME)
#     --open-app                   Open project in T3 Code Desktop after dispatch (`t3 app`)
#     --dry-run                    Print routing decision, exact command, and payload without sending
#
# Safety invariants:
#   - NEVER passes --wait (prevents external agents from blocking/timing out).
#   - ALWAYS sends payload via stdin `-` (immune to quoting/newline/long-text escaping issues).
#   - NEVER writes handoff bundles inside a Git working tree (zero repo pollution).
#   - Auto-routes to an existing active coordinator on --target-branch; fails closed on ambiguity.
#
# Compatible with macOS bash 3.2 (set -u) + Perl core JSON::PP.

set -u

die() { printf 't3-handoff: %s\n' "$*" >&2; exit 2; }
now_ts() { date +%Y%m%d-%H%M%S; }
now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

PLUGIN_ROOT=$(cd -P "$(dirname "$0")/.." && pwd -P) || die "cannot locate t3-workflow"
. "$PLUGIN_ROOT/scripts/t3-handoff-thread.sh" || die "cannot load T3 thread helper"

abs_existing_path() {
  _p="$1"
  [ -e "$_p" ] || die "path does not exist: $_p"
  perl -MCwd=abs_path -e '
    my $r = abs_path($ARGV[0]);
    exit 1 unless defined $r && length $r;
    print "$r\n";
  ' -- "$_p" || die "cannot resolve absolute path: $_p"
}

abs_target_dir() {
  _p="$1"
  perl -MFile::Spec -MCwd=abs_path -e '
    my $p = $ARGV[0];
    my $abs = File::Spec->rel2abs($p);
    my $cur = $abs;
    my @tail;
    while (!-e $cur) {
      my ($vol, $dirs, $file) = File::Spec->splitpath($cur);
      last if $cur eq "/" || !length($file);
      unshift @tail, $file;
      $dirs =~ s{/$}{} unless $dirs eq "/";
      $cur = $dirs;
    }
    my $base = (-e $cur) ? (abs_path($cur) // $cur) : $cur;
    $base =~ s{/$}{} unless $base eq "/";
    print join("/", $base, @tail), "\n";
  ' -- "$_p"
}

assert_outside_git_worktree() {
  _dir="$1"
  _probe="$_dir"
  while [ ! -d "$_probe" ]; do
    _parent=$(dirname "$_probe")
    [ "$_parent" != "$_probe" ] || break
    _probe="$_parent"
  done
  if [ -d "$_probe" ]; then
    _inside=$(git -C "$_probe" rev-parse --is-inside-work-tree 2>/dev/null || true)
    if [ "$_inside" = "true" ]; then
      die "refusing to write handoff bundle inside a Git working tree ($_dir). Use ~/.t3/scratch/handoffs or a directory outside any git repo."
    fi
  fi
}

sanitize_slug() {
  perl -e '
    my $s = $ARGV[0] // "";
    $s =~ s/[^A-Za-z0-9._-]+/-/g;
    $s =~ s/^-+|-+$//g;
    $s =~ s/-{2,}/-/g;
    $s = substr($s, 0, 48);
    $s = "handoff" unless length $s;
    print "$s\n";
  ' -- "$1"
}

default_handoff_root() {
  printf '%s\n' "${T3_HANDOFF_ROOT:-$HOME/.t3/scratch/handoffs}"
}

# Copy files into a fresh timestamped handoff directory outside git repos and write MANIFEST.json.
# Usage: create_handoff_bundle <out_root> <slug> <summary_file_or_empty> <file1> [<file2> ...]
# Prints: HANDOFF_DIR=... MANIFEST_FILE=... ARTIFACT_COUNT=... ARTIFACT_<i>=...
create_handoff_bundle() {
  _out_root="$1"; shift
  _raw_slug="$1"; shift
  _sum_file="$1"; shift

  _root_abs=$(abs_target_dir "$_out_root")
  assert_outside_git_worktree "$_root_abs"
  _slug=$(sanitize_slug "$_raw_slug")
  _ts=$(now_ts)
  _bundle="$_root_abs/${_ts}-${_slug}"
  _n=2
  while [ -e "$_bundle" ]; do
    _bundle="$_root_abs/${_ts}-${_slug}-${_n}"
    _n=$((_n + 1))
  done
  mkdir -p "$_bundle/artifacts" || die "cannot create handoff directory: $_bundle"

  _copied_list_file=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-files.XXXXXX") || die "cannot create temp file"
  _count=0
  for _src in "$@"; do
    [ -f "$_src" ] || { rm -f "$_copied_list_file"; die "artifact file not found or not a regular file: $_src"; }
    _src_abs=$(abs_existing_path "$_src")
    _base=$(basename "$_src_abs")
    _dst="$_bundle/artifacts/$_base"
    if [ -e "$_dst" ]; then
      _stem="${_base%.*}"
      _ext=""
      if [ "$_stem" != "$_base" ]; then
        _ext=".${_base##*.}"
      fi
      _k=2
      while [ -e "$_bundle/artifacts/${_stem}-${_k}${_ext}" ]; do
        _k=$((_k + 1))
      done
      _dst="$_bundle/artifacts/${_stem}-${_k}${_ext}"
    fi
    cp -p "$_src_abs" "$_dst" || { rm -f "$_copied_list_file"; die "failed to copy artifact $_src_abs -> $_dst"; }
    _count=$((_count + 1))
    printf '%s\t%s\n' "$_src_abs" "$_dst" >> "$_copied_list_file"
  done

  _brief_dst=""
  if [ -n "$_sum_file" ] && [ -s "$_sum_file" ]; then
    _brief_dst="$_bundle/HANDOFF-BRIEF.md"
    cp "$_sum_file" "$_brief_dst" || { rm -f "$_copied_list_file"; die "failed to write $_brief_dst"; }
  fi

  _manifest="$_bundle/MANIFEST.json"
  perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($manifest, $bundle, $slug, $now, $brief, $list_file) = @ARGV;
    my @arts;
    open my $lf, "<", $list_file or die "open list: $!\n";
    while (my $line = <$lf>) {
      chomp $line;
      next unless length $line;
      my ($src, $dst) = split /\t/, $line, 2;
      push @arts, { sourcePath => Encode::decode("UTF-8", $src), bundledPath => Encode::decode("UTF-8", $dst) };
    }
    close $lf;
    my $doc = {
      schemaVersion => 1,
      createdAt     => $now,
      slug          => $slug,
      handoffDir    => Encode::decode("UTF-8", $bundle),
      briefFile     => length($brief) ? Encode::decode("UTF-8", $brief) : "",
      artifacts     => \@arts,
    };
    my $json = JSON::PP->new->utf8->canonical->pretty->encode($doc);
    open my $oh, ">:raw", $manifest or die "write manifest: $!\n";
    print $oh $json or die "print manifest: $!\n";
    close $oh or die "close manifest: $!\n";
  ' -- "$_manifest" "$_bundle" "$_slug" "$(now_utc)" "$_brief_dst" "$_copied_list_file" || {
    rm -f "$_copied_list_file"
    die "failed to write MANIFEST.json"
  }

  printf 'HANDOFF_DIR=%s\n' "$_bundle"
  printf 'MANIFEST_FILE=%s\n' "$_manifest"
  [ -n "$_brief_dst" ] && printf 'BRIEF_FILE=%s\n' "$_brief_dst"
  printf 'ARTIFACT_COUNT=%s\n' "$_count"
  _idx=1
  while IFS=$(printf '\t') read -r _s _d; do
    [ -n "$_d" ] || continue
    printf 'ARTIFACT_%s=%s\n' "$_idx" "$_d"
    _idx=$((_idx + 1))
  done < "$_copied_list_file"
  rm -f "$_copied_list_file"
}

# ---------------------------------------------------------------- CLI ----

[ $# -ge 1 ] || die "usage: t3-handoff.sh <probe|list-coordinators|package|dispatch> [flags...]"
CMD="$1"; shift

case "$CMD" in
  -h|--help)
    sed -n '2,42p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
esac

PROJECT_ARG=""
TARGET_BRANCH_ARG=""
TARGET_BRANCH_EXPLICIT=0
TARGET_REF_CANON=""
TARGET_STREAM_ARG=""
STREAM_MARKER=""
THREAD_ID_ARG=""
NEW_THREAD_ARG=0
TITLE_ARG=""
SOURCE_ARG="Claude App"
UI_SIGN_OFF_ARG="none"
SLUG_ARG=""
OUT_ROOT_ARG=""
SUMMARY_ARG=""
SUMMARY_FILE_ARG=""
DECISIONS_ARG=""
NON_GOALS_ARG=""
PROVIDER_ARG="antigravity"
PROVIDER_EXPLICIT=0
MODEL_ARG="gemini-4-neon"
MODEL_EXPLICIT=0
WORKTREE_ARG=""
BRANCH_ARG=""
BASE_DIR_ARG=""
OPEN_APP_ARG=0
DRY_RUN_ARG=0

ARTIFACTS_RAW=()
COPY_ARTIFACTS_RAW=()
OPTIONS_RAW=()

while [ $# -gt 0 ]; do
  case "$1" in
    --project)        [ $# -ge 2 ] || die "--project requires a value"; PROJECT_ARG="$2"; shift 2 ;;
    --target-branch)  [ $# -ge 2 ] || die "--target-branch requires a value"; TARGET_BRANCH_ARG="$2"; TARGET_BRANCH_EXPLICIT=1; shift 2 ;;
    --stream)         [ $# -ge 2 ] || die "--stream requires a value"; TARGET_STREAM_ARG="$2"; shift 2 ;;
    --thread-id)      [ $# -ge 2 ] || die "--thread-id requires a value"; THREAD_ID_ARG="$2"; shift 2 ;;
    --new-thread)     NEW_THREAD_ARG=1; shift ;;
    --title)          [ $# -ge 2 ] || die "--title requires a value"; TITLE_ARG="$2"; shift 2 ;;
    --source)         [ $# -ge 2 ] || die "--source requires a value"; SOURCE_ARG="$2"; shift 2 ;;
    --ui-sign-off)    [ $# -ge 2 ] || die "--ui-sign-off requires a value"; UI_SIGN_OFF_ARG="$2"; shift 2 ;;
    --artifact)       [ $# -ge 2 ] || die "--artifact requires a value"; ARTIFACTS_RAW+=("$2"); shift 2 ;;
    --copy-artifact|--copy-file) [ $# -ge 2 ] || die "$1 requires a value"; COPY_ARTIFACTS_RAW+=("$2"); shift 2 ;;
    --slug)           [ $# -ge 2 ] || die "--slug requires a value"; SLUG_ARG="$2"; shift 2 ;;
    --out-root)       [ $# -ge 2 ] || die "--out-root requires a value"; OUT_ROOT_ARG="$2"; shift 2 ;;
    --summary)        [ $# -ge 2 ] || die "--summary requires a value"; SUMMARY_ARG="$2"; shift 2 ;;
    --summary-file)   [ $# -ge 2 ] || die "--summary-file requires a value"; SUMMARY_FILE_ARG="$2"; shift 2 ;;
    --decisions)      [ $# -ge 2 ] || die "--decisions requires a value"; DECISIONS_ARG="$2"; shift 2 ;;
    --non-goals)      [ $# -ge 2 ] || die "--non-goals requires a value"; NON_GOALS_ARG="$2"; shift 2 ;;
    --provider)       [ $# -ge 2 ] || die "--provider requires a value"; PROVIDER_ARG="$2"; PROVIDER_EXPLICIT=1; shift 2 ;;
    --model)          [ $# -ge 2 ] || die "--model requires a value"; MODEL_ARG="$2"; MODEL_EXPLICIT=1; shift 2 ;;
    --option)         [ $# -ge 2 ] || die "--option requires a value"; OPTIONS_RAW+=("$2"); shift 2 ;;
    --worktree)       [ $# -ge 2 ] || die "--worktree requires a value"; WORKTREE_ARG="$2"; shift 2 ;;
    --branch)         [ $# -ge 2 ] || die "--branch requires a value"; BRANCH_ARG="$2"; shift 2 ;;
    --base-dir)       [ $# -ge 2 ] || die "--base-dir requires a value"; BASE_DIR_ARG="$2"; shift 2 ;;
    --open-app)       OPEN_APP_ARG=1; shift ;;
    --dry-run)        DRY_RUN_ARG=1; shift ;;
    --wait)           die "--wait is forbidden in t3-handoff (external agents must never block waiting for a T3 turn)" ;;
    -h|--help)        sed -n '2,42p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)                die "unknown argument: $1" ;;
  esac
done

case "$UI_SIGN_OFF_ARG" in
  completed|pending|none) ;;
  *) die "invalid --ui-sign-off '$UI_SIGN_OFF_ARG' (must be completed|pending|none)" ;;
esac

if [ "$TARGET_BRANCH_EXPLICIT" -eq 1 ] || [ -n "$TARGET_STREAM_ARG" ]; then
  _raw_branch="$TARGET_BRANCH_ARG"
  _raw_stream="$TARGET_STREAM_ARG"
  _canon_args=(group canonicalize)
  [ "$TARGET_BRANCH_EXPLICIT" -eq 1 ] && _canon_args+=(--target "$_raw_branch")
  [ -n "$_raw_stream" ] && _canon_args+=(--stream "$_raw_stream")
  _canon_err=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-canon-err.XXXXXX") || die "cannot create temp file"
  if ! _canon_json=$(python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" "${_canon_args[@]}" 2>"$_canon_err"); then
    _cmsg=$(cat "$_canon_err" 2>/dev/null | tr '\r\n' ' ')
    rm -f "$_canon_err"
    die "invalid target/stream (target='$_raw_branch', stream='$_raw_stream'): $_cmsg"
  fi
  rm -f "$_canon_err"
  _canon_kv=$(perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my $d = JSON::PP->new->utf8->decode($ARGV[0]);
    for my $k (["TARGET_REF_CANON","targetRef"], ["TARGET_STREAM_ARG","stream"], ["STREAM_MARKER","marker"]) {
      print Encode::encode("UTF-8", $k->[0] . "=" . ($d->{$k->[1]} // "") . "\n");
    }
  ' -- "$_canon_json") || die "cannot parse canonicalize output"
  TARGET_REF_CANON=$(printf '%s\n' "$_canon_kv" | sed -n 's/^TARGET_REF_CANON=//p' | head -n 1)
  TARGET_STREAM_ARG=$(printf '%s\n' "$_canon_kv" | sed -n 's/^TARGET_STREAM_ARG=//p' | head -n 1)
  STREAM_MARKER=$(printf '%s\n' "$_canon_kv" | sed -n 's/^STREAM_MARKER=//p' | head -n 1)
  if [ -n "$TARGET_REF_CANON" ]; then
    _trimmed_branch=$(perl -MEncode -e '
      my $s = Encode::decode("UTF-8", $ARGV[0] // "");
      $s =~ s/\A\s+|\s+\z//gu;
      print Encode::encode("UTF-8", $s);
    ' -- "$_raw_branch")
    case "$_trimmed_branch" in
      refs/*) TARGET_BRANCH_ARG="$TARGET_REF_CANON" ;;
      *)      TARGET_BRANCH_ARG="${TARGET_REF_CANON#refs/heads/}" ;;
    esac
  fi
fi

emit_dispatch_result() {
  _ed_mode="$1"
  _ed_dry="$2"
  _ed_tid="$3"
  _ed_link="$4"
  _ed_app="$5"
  printf 'MODE=%s\n' "$_ed_mode"
  printf 'DRY_RUN=%s\n' "$_ed_dry"
  printf 'THREAD_ID=%s\n' "$_ed_tid"
  printf 'THREAD_LINK=%s\n' "$_ed_link"
  printf 'PROJECT=%s\n' "$PROJECT_ARG"
  printf 'TARGET_BRANCH=%s\n' "$TARGET_BRANCH_ARG"
  printf 'TARGET_STREAM=%s\n' "$TARGET_STREAM_ARG"
  printf 'UI_SIGN_OFF=%s\n' "$UI_SIGN_OFF_ARG"
  printf 'HANDOFF_DIR=%s\n' "$_handoff_dir"
  printf 'ARTIFACTS_COUNT=%s\n' "$_art_count"
  printf 'APP_OPENED=%s\n' "$_ed_app"
}

case "$CMD" in
  probe)
    T3=$(resolve_t3_bin)
    printf 'T3_BIN=%s\n' "$T3"
    if [ -n "$PROJECT_ARG" ]; then
      _tmp_j=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-probe.XXXXXX") || die "cannot create temp file"
      trap 'rm -f "$_tmp_j"' EXIT
      fetch_threads_json "$T3" "$PROJECT_ARG" "$BASE_DIR_ARG" "$_tmp_j"
      printf 'REACHABLE=1\n'
      analyze_coordinators "$_tmp_j" "$TARGET_BRANCH_ARG" "$PROJECT_ARG" "$TARGET_STREAM_ARG"
    else
      if ! "$T3" status >/dev/null 2>&1; then
        die "t3 status failed — start /Applications/T3 Code (Beta).app or run 't3 up' on the Mac host"
      fi
      printf 'REACHABLE=1\n'
    fi
    ;;

  list-coordinators)
    [ -n "$PROJECT_ARG" ] || die "list-coordinators requires --project <path|id>"
    T3=$(resolve_t3_bin)
    _tmp_j=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-list.XXXXXX") || die "cannot create temp file"
    trap 'rm -f "$_tmp_j"' EXIT
    fetch_threads_json "$T3" "$PROJECT_ARG" "$BASE_DIR_ARG" "$_tmp_j"
    analyze_coordinators "$_tmp_j" "$TARGET_BRANCH_ARG" "$PROJECT_ARG" "$TARGET_STREAM_ARG"
    ;;

  package)
    [ -n "$SLUG_ARG" ] || die "package requires --slug <name>"
    _root="${OUT_ROOT_ARG:-$(default_handoff_root)}"
    _tmp_sum=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-sum.XXXXXX") || die "cannot create temp file"
    trap 'rm -f "$_tmp_sum"' EXIT
    if [ -n "$SUMMARY_FILE_ARG" ]; then
      [ -f "$SUMMARY_FILE_ARG" ] || die "--summary-file not found: $SUMMARY_FILE_ARG"
      cat "$SUMMARY_FILE_ARG" > "$_tmp_sum"
    elif [ -n "$SUMMARY_ARG" ]; then
      printf '%s\n' "$SUMMARY_ARG" > "$_tmp_sum"
    fi
    if [ "${#COPY_ARTIFACTS_RAW[@]}" -gt 0 ]; then
      create_handoff_bundle "$_root" "$SLUG_ARG" "$_tmp_sum" "${COPY_ARTIFACTS_RAW[@]}"
    else
      create_handoff_bundle "$_root" "$SLUG_ARG" "$_tmp_sum"
    fi
    ;;

  dispatch)
    [ -n "$PROJECT_ARG" ] || die "dispatch requires --project <path|id>"
    if [ -n "$THREAD_ID_ARG" ] && [ "$NEW_THREAD_ARG" -eq 1 ]; then
      die "cannot combine --thread-id and --new-thread"
    fi
    if [ -n "$SUMMARY_FILE_ARG" ] && [ -n "$SUMMARY_ARG" ]; then
      die "pass either --summary or --summary-file, not both"
    fi

    _tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/t3-handoff-run.XXXXXX") || die "cannot create temp dir"
    trap 'rm -rf "$_tmp_dir"' EXIT
    _sum_file="$_tmp_dir/summary.md"
    : > "$_sum_file"
    if [ -n "$SUMMARY_FILE_ARG" ]; then
      [ -f "$SUMMARY_FILE_ARG" ] || die "--summary-file not found: $SUMMARY_FILE_ARG"
      cat "$SUMMARY_FILE_ARG" > "$_sum_file"
    elif [ -n "$SUMMARY_ARG" ]; then
      printf '%s\n' "$SUMMARY_ARG" > "$_sum_file"
    fi

    # Collect & validate artifact paths (copying --copy-artifact into ~/.t3/scratch/handoffs/ outside git)
    _art_list="$_tmp_dir/artifacts.txt"
    : > "$_art_list"
    _handoff_dir=""
    if [ "${#COPY_ARTIFACTS_RAW[@]}" -gt 0 ]; then
      _eff_slug="${SLUG_ARG:-${TARGET_BRANCH_ARG:-design-handoff}}"
      _root="${OUT_ROOT_ARG:-$(default_handoff_root)}"
      _pkg_out=$(create_handoff_bundle "$_root" "$_eff_slug" "$_sum_file" "${COPY_ARTIFACTS_RAW[@]}")
      _handoff_dir=$(printf '%s\n' "$_pkg_out" | sed -n 's/^HANDOFF_DIR=//p' | head -n 1)
      printf '%s\n' "$_pkg_out" | sed -n 's/^ARTIFACT_[0-9][0-9]*=//p' >> "$_art_list"
    fi
    if [ "${#ARTIFACTS_RAW[@]}" -gt 0 ]; then
      for _af in "${ARTIFACTS_RAW[@]}"; do
        [ -f "$_af" ] || die "artifact file does not exist or is not a regular file: $_af"
        abs_existing_path "$_af" >> "$_art_list"
      done
    fi
    _art_count=$(grep -c . "$_art_list" 2>/dev/null || printf '0')

    # Resolve T3 CLI (unless pure dry-run without auto-routing or opaque-project verification)
    T3=""
    if [ "$DRY_RUN_ARG" -eq 0 ] || { [ -z "$THREAD_ID_ARG" ] && [ "$NEW_THREAD_ARG" -eq 0 ] && { [ -n "$TARGET_BRANCH_ARG" ] || [ -n "$TARGET_STREAM_ARG" ]; }; } || { [ -n "$THREAD_ID_ARG" ] && [ ! -d "$PROJECT_ARG" ]; }; then
      T3=$(resolve_t3_bin)
    else
      T3=$(resolve_t3_bin 2>/dev/null || printf 't3')
    fi

    # Determine routing mode: send vs start (prevent dual coordinators on same branch/stream)
    _mode=""
    _dest_tid="$THREAD_ID_ARG"
    _dest_link=""
    if [ -n "$_dest_tid" ]; then
      _threads_json=""
      if [ ! -d "$PROJECT_ARG" ] && [ -n "$T3" ] && [ -x "$T3" ]; then
        _threads_json="$_tmp_dir/threads.json"
        fetch_threads_json "$T3" "$PROJECT_ARG" "$BASE_DIR_ARG" "$_threads_json" 2>/dev/null || _threads_json=""
      fi
      verify_explicit_thread_target "$PROJECT_ARG" "$_dest_tid" "$_threads_json"
      _mode="send"
    elif [ "$NEW_THREAD_ARG" -eq 1 ]; then
      _mode="start"
    elif [ -n "$TARGET_BRANCH_ARG" ] || [ -n "$TARGET_STREAM_ARG" ]; then
      _threads_json="$_tmp_dir/threads.json"
      fetch_threads_json "$T3" "$PROJECT_ARG" "$BASE_DIR_ARG" "$_threads_json"
      _coord_info=$(analyze_coordinators "$_threads_json" "$TARGET_BRANCH_ARG" "$PROJECT_ARG" "$TARGET_STREAM_ARG") || exit $?
      _mcount=$(printf '%s\n' "$_coord_info" | sed -n 's/^MATCH_COUNT=//p' | head -n 1)
      if [ "${_mcount:-0}" -eq 1 ]; then
        _mode="send"
        _dest_tid=$(printf '%s\n' "$_coord_info" | sed -n 's/^MATCH_THREAD_ID=//p' | head -n 1)
        _dest_link=$(printf '%s\n' "$_coord_info" | sed -n 's/^MATCH_THREAD_LINK=//p' | head -n 1)
      elif [ "${_mcount:-0}" -gt 1 ]; then
        printf 't3-handoff: ambiguous active coordinator threads matching target branch "%s" stream "%s" (%s matches). Re-run with --stream <STREAM>, --thread-id <ID>, or --new-thread:\n' "$TARGET_BRANCH_ARG" "$TARGET_STREAM_ARG" "$_mcount" >&2
        printf '%s\n' "$_coord_info" | grep '^CANDIDATE|' >&2
        exit 2
      else
        _mode="start"
      fi
    else
      _mode="start"
    fi

    _payload_file="$_tmp_dir/payload.md"
    build_handoff_payload "$_payload_file" "$_mode" "$SOURCE_ARG" "$PROJECT_ARG" "$TARGET_BRANCH_ARG" \
      "$UI_SIGN_OFF_ARG" "$_handoff_dir" "$_art_list" "$_sum_file" "$DECISIONS_ARG" "$NON_GOALS_ARG" "$TARGET_STREAM_ARG"

    # Assemble exact t3 CLI command (NEVER --wait; ALWAYS stdin `-`)
    CMD_ARR=("$T3" "thread")
    if [ "$_mode" = "send" ]; then
      CMD_ARR+=("send")
      [ -n "$BASE_DIR_ARG" ] && CMD_ARR+=("--base-dir" "$BASE_DIR_ARG")
      CMD_ARR+=("--json" "$_dest_tid" "-")
    else
      CMD_ARR+=("start")
      [ -n "$BASE_DIR_ARG" ] && CMD_ARR+=("--base-dir" "$BASE_DIR_ARG")
      _eff_title="$TITLE_ARG"
      if [ -z "$_eff_title" ]; then
        if [ -n "$TARGET_BRANCH_ARG" ] && [ -n "$STREAM_MARKER" ]; then
          _eff_title="[Handoff] $TARGET_BRANCH_ARG $STREAM_MARKER"
        elif [ -n "$TARGET_BRANCH_ARG" ]; then
          _eff_title="[Handoff] $TARGET_BRANCH_ARG"
        elif [ -n "$SLUG_ARG" ]; then
          _eff_title="[Handoff] $SLUG_ARG"
        else
          _eff_title="[Handoff] External Design Handoff"
        fi
      else
        _eff_title=$(perl -MEncode -e '
          use strict; use warnings;
          my ($t, $mk, $tb) = map { Encode::decode("UTF-8", $_ // "") } @ARGV;
          $t =~ s/(?:\s*\[stream:[^\]]+\])+\s*\z//g;
          $t =~ s/\s+\z//;
          if (length($mk)) {
            $t = length($t) ? "$t $mk" : $mk;
          } elsif (!length($t)) {
            $t = length($tb) ? "[Handoff] $tb" : "[Handoff] External Design Handoff";
          }
          print Encode::encode("UTF-8", $t);
        ' -- "$_eff_title" "$STREAM_MARKER" "$TARGET_BRANCH_ARG")
      fi
      CMD_ARR+=("--title" "$_eff_title")
      append_start_model_args
      [ -n "$WORKTREE_ARG" ] && CMD_ARR+=("--worktree" "$WORKTREE_ARG")
      [ -n "$BRANCH_ARG" ] && CMD_ARR+=("--branch" "$BRANCH_ARG")
      CMD_ARR+=("--json" "$PROJECT_ARG" "-")
    fi

    if [ "$DRY_RUN_ARG" -eq 1 ]; then
      emit_dispatch_result "$_mode" "1" "$_dest_tid" "$_dest_link" "0"
      printf 'COMMAND='
      printf '%q ' "${CMD_ARR[@]}"
      printf '\n'
      printf -- '--- PAYLOAD BEGIN ---\n'
      cat "$_payload_file"
      printf -- '--- PAYLOAD END ---\n'
      exit 0
    fi

    _resp_file="$_tmp_dir/resp.json"
    _err_file="$_tmp_dir/err.txt"
    if ! "${CMD_ARR[@]}" < "$_payload_file" > "$_resp_file" 2>"$_err_file"; then
      _rc=$?
      _emsg=$(cat "$_err_file" 2>/dev/null | tr '\r\n' ' ')
      die "t3 thread $_mode failed (exit $_rc: $_emsg). Verify T3 Code Desktop is running and project/thread is valid."
    fi

    _parsed=$(parse_t3_dispatch_result "$_resp_file" "$_dest_tid")
    _out_tid=$(printf '%s\n' "$_parsed" | sed -n 's/^THREAD_ID=//p' | head -n 1)
    _out_link=$(printf '%s\n' "$_parsed" | sed -n 's/^THREAD_LINK=//p' | head -n 1)
    [ -n "$_out_link" ] || _out_link="$_dest_link"

    _app_opened=0
    if [ "$OPEN_APP_ARG" -eq 1 ]; then
      if [ -n "$BASE_DIR_ARG" ]; then
        "$T3" app --base-dir "$BASE_DIR_ARG" "$PROJECT_ARG" >/dev/null 2>&1 && _app_opened=1 || true
      else
        "$T3" app "$PROJECT_ARG" >/dev/null 2>&1 && _app_opened=1 || true
      fi
    fi

    emit_dispatch_result "$_mode" "0" "$_out_tid" "$_out_link" "$_app_opened"
    ;;

  *)
    die "unknown subcommand: $CMD (expected probe|list-coordinators|package|dispatch)"
    ;;
esac
