#!/usr/bin/env bash
# t3-handoff.sh — deterministic design/plan handoff packager and T3 Code CLI
# dispatcher for external local agents (Claude Desktop Code/Cowork, Claude Code,
# Codex, etc.) handing finalized artifacts into $t3-branch-coordinator
# (t3-workflow v1.6.0).
#
# Subcommands:
#   probe [--project PATH_OR_ID] [--base-dir DIR]
#   list-coordinators --project PATH_OR_ID [--target-branch BRANCH] [--base-dir DIR]
#   package --slug SLUG [--out-root DIR] [--copy-file PATH]... [--summary TEXT | --summary-file FILE]
#   dispatch --project PATH_OR_ID [options]
#     --target-branch BRANCH       Target release/feature branch for coordinator routing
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
#     --provider ID                Provider for new thread (default: antigravity)
#     --model SLUG                 Model for new thread (default: gemini-4-neon)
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

SELF_VERSION="1.6.0"
die() { printf 't3-handoff: %s\n' "$*" >&2; exit 2; }
now_ts() { date +%Y%m%d-%H%M%S; }
now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

resolve_t3_bin() {
  if [ -n "${T3_BIN:-}" ]; then
    if [ -x "$T3_BIN" ]; then
      printf '%s\n' "$T3_BIN"
      return 0
    fi
    die "T3_BIN='$T3_BIN' is not executable"
  fi
  if command -v t3 >/dev/null 2>&1; then
    command -v t3
    return 0
  fi
  for cand in "$HOME/.local/bin/t3" "/opt/homebrew/bin/t3" "/usr/local/bin/t3"; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  die "t3 CLI not found (checked PATH, ~/.local/bin/t3, /opt/homebrew/bin/t3, /usr/local/bin/t3). Install T3 Code CLI or run this handoff on the Mac host where T3 Code is installed."
}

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

# Run `t3 thread list --project <proj> --json` and fail with helpful diagnostics if server unreachable.
fetch_threads_json() {
  _t3="$1"
  _proj="$2"
  _bdir="$3"
  _out_file="$4"
  _err_file=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-err.XXXXXX") || die "cannot create temp file"
  if [ -n "$_bdir" ]; then
    "$_t3" thread list --base-dir "$_bdir" --project "$_proj" --json > "$_out_file" 2>"$_err_file"
  else
    "$_t3" thread list --project "$_proj" --json > "$_out_file" 2>"$_err_file"
  fi
  _rc=$?
  if [ "$_rc" -ne 0 ]; then
    _err_msg=$(cat "$_err_file" 2>/dev/null | tr '\r\n' ' ')
    rm -f "$_err_file"
    die "cannot reach T3 Code server via '$_t3 thread list --project $_proj --json' (exit $_rc: $_err_msg). Start /Applications/T3 Code (Beta).app or run 't3 service status' / 't3 up' on the Mac host."
  fi
  rm -f "$_err_file"
}

# Filter active top-level coordinator threads from t3 thread list JSON.
# Outputs key=value summary + CANDIDATE| lines.
analyze_coordinators() {
  _json_file="$1"
  _target_branch="$2"
  perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($jf, $tb_raw) = @ARGV;
    my $tb = Encode::decode("UTF-8", $tb_raw // "");
    open my $fh, "<:raw", $jf or die "cannot read $jf: $!\n";
    local $/; my $raw = <$fh>;
    close $fh;
    my $arr = eval { JSON::PP->new->utf8->decode($raw) };
    die "invalid JSON from t3 thread list: $@\n" if $@ || ref($arr) ne "ARRAY";

    my @active_coords;
    for my $t (@$arr) {
      next unless ref($t) eq "HASH";
      next if $t->{settled};
      my $tid = $t->{threadId} // "";
      next unless length $tid;
      # Skip launched task cards (mcp:launch:*) and subagent threads
      next if $tid =~ /\Amcp:launch:/;
      next if defined($t->{relationshipToParent}) && $t->{relationshipToParent} ne "" && $t->{relationshipToParent} ne "fork";
      push @active_coords, $t;
    }

    my @matches;
    if (length $tb) {
      my $tb_lc = lc($tb);
      (my $tail = $tb_lc) =~ s{\A.*/}{};
      # Only use suffix token when it is specific enough (e.g. version like 1.6.0 or >= 4 chars and not generic main/master/dev)
      my %generic = map { $_ => 1 } qw(main master dev develop staging prod release beta alpha feat fix perf chore);
      my $use_tail = (length($tail) >= 4 && !$generic{$tail}) ? 1 : 0;

      for my $t (@active_coords) {
        my $title_lc = lc($t->{title} // "");
        my $matched = 0;
        if (index($title_lc, $tb_lc) >= 0) {
          $matched = 1;
        } elsif ($use_tail) {
          # Word/boundary-safe match so "1.5" does not match "1.5.2", while "1.6.0" matches "创建 1.6.0 功能分支"
          my $q = quotemeta($tail);
          if ($title_lc =~ /(?:^|[^A-Za-z0-9._-])$q(?:$|[^A-Za-z0-9._-])/) {
            $matched = 1;
          }
        }
        push @matches, $t if $matched;
      }
    }

    my $out = sub { print STDOUT Encode::encode("UTF-8", $_[0] . "\n"); };
    $out->("ACTIVE_COORDINATORS_COUNT=" . scalar(@active_coords));
    $out->("MATCH_COUNT=" . scalar(@matches));
    $out->("MATCH_THREAD_IDS=" . join(",", map { $_->{threadId} // "" } @matches));
    if (@matches == 1) {
      $out->("MATCH_THREAD_ID=" . ($matches[0]{threadId} // ""));
      $out->("MATCH_THREAD_TITLE=" . ($matches[0]{title} // ""));
      $out->("MATCH_THREAD_LINK=" . ($matches[0]{link} // ""));
    }
    my $show = length($tb) ? \@matches : \@active_coords;
    for my $t (@$show) {
      my $title = $t->{title} // ""; $title =~ s/[\r\n\t]+/ /g;
      $out->(sprintf("CANDIDATE|%s|%s|%s|%s",
        $t->{threadId} // "",
        $t->{status} // "",
        $title,
        $t->{link} // "",
      ));
    }
  ' -- "$_json_file" "$_target_branch" || die "failed to parse t3 thread list output"
}

# Build standardized handoff Markdown payload into a file.
build_handoff_payload() {
  _out_file="$1"
  _mode="$2"
  _source="$3"
  _project="$4"
  _target_branch="$5"
  _ui_sign_off="$6"
  _handoff_dir="$7"
  _artifacts_file="$8"
  _summary_file="$9"
  _decisions="${10}"
  _non_goals="${11}"

  {
    if [ "$_mode" = "start" ]; then
      printf '$t3-branch-coordinator\n\n'
    fi
    printf '<!-- T3_HANDOFF_V1 -->\n'
    printf '## 外部设计 / 方案交接（Handoff）\n'
    printf -- '- **HANDOFF_SOURCE**: `%s`\n' "$_source"
    printf -- '- **TARGET_PROJECT**: `%s`\n' "$_project"
    printf -- '- **TARGET_BRANCH**: `%s`\n' "${_target_branch:-待确认}"
    printf -- '- **UI_SIGN_OFF**: `%s`\n' "$_ui_sign_off"
    if [ -n "$_handoff_dir" ]; then
      printf -- '- **HANDOFF_DIR**: `%s`\n' "$_handoff_dir"
    fi
    printf '\n'

    if [ -s "$_artifacts_file" ]; then
      printf '### 定稿产物清单（绝对路径）\n'
      while IFS= read -r _ap; do
        [ -n "$_ap" ] || continue
        printf -- '- `%s`\n' "$_ap"
      done < "$_artifacts_file"
      printf '\n'
    fi

    if [ -s "$_summary_file" ]; then
      printf '### 需求与设计定稿摘要\n'
      cat "$_summary_file"
      printf '\n\n'
    fi

    if [ -n "$_decisions" ]; then
      printf '### 已确认的产品 / 交互决策\n%s\n\n' "$_decisions"
    fi

    if [ -n "$_non_goals" ]; then
      printf '### 明确 Non-goals\n%s\n\n' "$_non_goals"
    fi

    printf '### 统筹接手指令\n'
    if [ "$_ui_sign_off" = "completed" ]; then
      printf -- '- **UI 已在外部由用户拍板（`UI_SIGN_OFF=completed`）**：请直接读取并核验上述定稿产物绝对路径，**跳过 Step 2a 双模型 UI 出图**，进入 Step 2 风险路由确认与 Step 3 任务卡派发（并将上述定稿绝对路径原样透传进任务卡）。\n'
    elif [ "$_ui_sign_off" = "pending" ]; then
      printf -- '- **UI 尚待拍板（`UI_SIGN_OFF=pending`）**：请参考上述草稿继续执行 Step 2a UI 方案确认后再派发任务卡。\n'
    else
      printf -- '- 本次交接不涉及外部 UI 拍板跳过项，请按 `$t3-branch-coordinator` 标准流程核验后推进。\n'
    fi
    if [ "$_mode" = "start" ]; then
      printf -- '- 请按 `$t3-branch-coordinator` Step 0 绑定/确认目标分支 `%s`，完成代码核查与简短业务确认后派发任务卡。\n' "${_target_branch:-<TARGET_BRANCH>}"
    else
      printf -- '- 本消息已投递至当前活跃统筹线程，请结合既有分支绑定与账本直接接手评估并安排任务卡。\n'
    fi
  } > "$_out_file" || die "failed to write payload file $_out_file"
}

# Parse `t3 thread start --json` or `t3 thread send --json` output into THREAD_ID and THREAD_LINK.
parse_t3_dispatch_result() {
  _raw_file="$1"
  _fallback_tid="$2"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($f, $fb) = @ARGV;
    open my $fh, "<:raw", $f or die "open $f: $!\n";
    local $/; my $raw = <$fh>;
    close $fh;
    $raw =~ s/^\s+|\s+$//g;
    my ($tid, $link) = ("", "");
    my $j = eval { JSON::PP->new->utf8->decode($raw) };
    if (!$@ && ref($j) eq "HASH") {
      $tid  = $j->{threadId} // $j->{id} // ($j->{thread} && ref($j->{thread}) eq "HASH" ? ($j->{thread}{threadId} // $j->{thread}{id} // "") : "");
      $link = $j->{link} // $j->{url} // ($j->{thread} && ref($j->{thread}) eq "HASH" ? ($j->{thread}{link} // $j->{thread}{url} // "") : "");
    } elsif (length($raw) && $raw !~ /\s/) {
      $tid = $raw;
    }
    $tid = $fb if !length($tid) && length($fb);
    print "THREAD_ID=$tid\n";
    print "THREAD_LINK=$link\n";
  ' -- "$_raw_file" "$_fallback_tid"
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
    --target-branch)  [ $# -ge 2 ] || die "--target-branch requires a value"; TARGET_BRANCH_ARG="$2"; shift 2 ;;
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

case "$CMD" in
  probe)
    T3=$(resolve_t3_bin)
    printf 'T3_BIN=%s\n' "$T3"
    if [ -n "$PROJECT_ARG" ]; then
      _tmp_j=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-probe.XXXXXX") || die "cannot create temp file"
      trap 'rm -f "$_tmp_j"' EXIT
      fetch_threads_json "$T3" "$PROJECT_ARG" "$BASE_DIR_ARG" "$_tmp_j"
      printf 'REACHABLE=1\n'
      analyze_coordinators "$_tmp_j" "$TARGET_BRANCH_ARG"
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
    analyze_coordinators "$_tmp_j" "$TARGET_BRANCH_ARG"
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

    # Resolve T3 CLI (unless pure dry-run without auto-routing query)
    T3=""
    if [ "$DRY_RUN_ARG" -eq 0 ] || { [ -z "$THREAD_ID_ARG" ] && [ "$NEW_THREAD_ARG" -eq 0 ] && [ -n "$TARGET_BRANCH_ARG" ]; }; then
      T3=$(resolve_t3_bin)
    else
      T3=$(resolve_t3_bin 2>/dev/null || printf 't3')
    fi

    # Determine routing mode: send vs start (prevent dual coordinators on same branch)
    _mode=""
    _dest_tid="$THREAD_ID_ARG"
    _dest_link=""
    if [ -n "$_dest_tid" ]; then
      _mode="send"
    elif [ "$NEW_THREAD_ARG" -eq 1 ]; then
      _mode="start"
    elif [ -n "$TARGET_BRANCH_ARG" ]; then
      _threads_json="$_tmp_dir/threads.json"
      fetch_threads_json "$T3" "$PROJECT_ARG" "$BASE_DIR_ARG" "$_threads_json"
      _coord_info=$(analyze_coordinators "$_threads_json" "$TARGET_BRANCH_ARG")
      _mcount=$(printf '%s\n' "$_coord_info" | sed -n 's/^MATCH_COUNT=//p' | head -n 1)
      if [ "${_mcount:-0}" -eq 1 ]; then
        _mode="send"
        _dest_tid=$(printf '%s\n' "$_coord_info" | sed -n 's/^MATCH_THREAD_ID=//p' | head -n 1)
        _dest_link=$(printf '%s\n' "$_coord_info" | sed -n 's/^MATCH_THREAD_LINK=//p' | head -n 1)
      elif [ "${_mcount:-0}" -gt 1 ]; then
        printf 't3-handoff: ambiguous active coordinator threads matching target branch "%s" (%s matches). Re-run with --thread-id <ID> or --new-thread:\n' "$TARGET_BRANCH_ARG" "$_mcount" >&2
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
      "$UI_SIGN_OFF_ARG" "$_handoff_dir" "$_art_list" "$_sum_file" "$DECISIONS_ARG" "$NON_GOALS_ARG"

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
        if [ -n "$TARGET_BRANCH_ARG" ]; then
          _eff_title="[Handoff] $TARGET_BRANCH_ARG"
        elif [ -n "$SLUG_ARG" ]; then
          _eff_title="[Handoff] $SLUG_ARG"
        else
          _eff_title="[Handoff] 外部设计交接"
        fi
      fi
      CMD_ARR+=("--title" "$_eff_title")
      CMD_ARR+=("--provider" "$PROVIDER_ARG" "--model" "$MODEL_ARG")
      if [ "${#OPTIONS_RAW[@]}" -gt 0 ]; then
        for _opt in "${OPTIONS_RAW[@]}"; do
          CMD_ARR+=("--option" "$_opt")
        done
      elif [ "$PROVIDER_EXPLICIT" -eq 0 ] && [ "$MODEL_EXPLICIT" -eq 0 ]; then
        CMD_ARR+=("--option" "thought_level=high")
      fi
      [ -n "$WORKTREE_ARG" ] && CMD_ARR+=("--worktree" "$WORKTREE_ARG")
      [ -n "$BRANCH_ARG" ] && CMD_ARR+=("--branch" "$BRANCH_ARG")
      CMD_ARR+=("--json" "$PROJECT_ARG" "-")
    fi

    if [ "$DRY_RUN_ARG" -eq 1 ]; then
      printf 'MODE=%s\n' "$_mode"
      printf 'DRY_RUN=1\n'
      printf 'THREAD_ID=%s\n' "$_dest_tid"
      printf 'THREAD_LINK=%s\n' "$_dest_link"
      printf 'PROJECT=%s\n' "$PROJECT_ARG"
      printf 'TARGET_BRANCH=%s\n' "$TARGET_BRANCH_ARG"
      printf 'UI_SIGN_OFF=%s\n' "$UI_SIGN_OFF_ARG"
      printf 'HANDOFF_DIR=%s\n' "$_handoff_dir"
      printf 'ARTIFACTS_COUNT=%s\n' "$_art_count"
      printf 'APP_OPENED=0\n'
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

    printf 'MODE=%s\n' "$_mode"
    printf 'DRY_RUN=0\n'
    printf 'THREAD_ID=%s\n' "$_out_tid"
    printf 'THREAD_LINK=%s\n' "$_out_link"
    printf 'PROJECT=%s\n' "$PROJECT_ARG"
    printf 'TARGET_BRANCH=%s\n' "$TARGET_BRANCH_ARG"
    printf 'UI_SIGN_OFF=%s\n' "$UI_SIGN_OFF_ARG"
    printf 'HANDOFF_DIR=%s\n' "$_handoff_dir"
    printf 'ARTIFACTS_COUNT=%s\n' "$_art_count"
    printf 'APP_OPENED=%s\n' "$_app_opened"
    ;;

  *)
    die "unknown subcommand: $CMD (expected probe|list-coordinators|package|dispatch)"
    ;;
esac
