#!/usr/bin/env bash
# t3-delegate-dispatch.sh — deterministic, fail-closed `delegate_task` payload builder
# and Universal ACP Fallback dispatcher (v1.0.0).
#
# Prevents post-compaction schema drift (e.g. mixing create_threads fields like `prompt`,
# `workspaceStrategy`, `await`, invalid `role: "reviewer"`, or mistakenly passing
# `runtimeMode: "approval-required"` for read-only delegates).
#
# Allowed delegate_task fields:
#   task, target{providerInstanceId, model, [driverKind], [options]},
#   role, isolation, mode, [clientRequestId], [title], [runtimeMode (omitted by default)]
#
# Usage:
#   t3-delegate-dispatch.sh \
#     --provider PROVIDER_INSTANCE_ID \
#     --model MODEL_ID \
#     [--driver-kind DRIVER_KIND] \
#     [--options-json '{"reasoningEffort":"high"}'] \
#     --role implementation|research|review|design|test|general \
#     [--isolation shared|worktree]                    (default: shared)
#     [--mode async|sync]                              (default: async)
#     [--client-request-id ID] \
#     [--title TITLE] \
#     (--task-file PATH|- | --task TEXT) \
#     [--runtime-mode inherit|auto-accept-edits|auto|full-access] \
#     [--allow-approval-required] \
#     [--dry-run]
#
# Compatible with macOS bash 3.2 + Perl core JSON::PP.

set -u

die() { printf 't3-delegate-dispatch: %s\n' "$*" >&2; exit 2; }

usage() {
  sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
}

provider=""
model=""
driver_kind=""
options_json=""
options_set=0
role=""
isolation="shared"
mode="async"
client_req_id=""
title=""
task_file=""
task_text=""
task_set=0
runtime_mode=""
allow_approval_req=0
dry_run=0

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --provider)
      [ $# -ge 2 ] || die "--provider requires a value"
      provider="$2"; shift 2 ;;
    --model)
      [ $# -ge 2 ] || die "--model requires a value"
      model="$2"; shift 2 ;;
    --driver-kind)
      [ $# -ge 2 ] || die "--driver-kind requires a value"
      driver_kind="$2"; shift 2 ;;
    --options-json)
      [ $# -ge 2 ] || die "--options-json requires a JSON object"
      options_json="$2"; options_set=1; shift 2 ;;
    --role)
      [ $# -ge 2 ] || die "--role requires a value"
      role="$2"; shift 2 ;;
    --isolation)
      [ $# -ge 2 ] || die "--isolation requires shared|worktree"
      isolation="$2"; shift 2 ;;
    --mode)
      [ $# -ge 2 ] || die "--mode requires async|sync"
      mode="$2"; shift 2 ;;
    --client-request-id)
      [ $# -ge 2 ] || die "--client-request-id requires a value"
      client_req_id="$2"; shift 2 ;;
    --title)
      [ $# -ge 2 ] || die "--title requires a value"
      title="$2"; shift 2 ;;
    --task-file)
      [ $# -ge 2 ] || die "--task-file requires a path (or - for stdin)"
      [ "$task_set" -eq 0 ] || die "pass either --task-file or --task, not both"
      task_file="$2"; task_set=1; shift 2 ;;
    --task)
      [ $# -ge 2 ] || die "--task requires text"
      [ "$task_set" -eq 0 ] || die "pass either --task-file or --task, not both"
      task_text="$2"; task_set=1; shift 2 ;;
    --runtime-mode)
      [ $# -ge 2 ] || die "--runtime-mode requires a value"
      runtime_mode="$2"; shift 2 ;;
    --allow-approval-required)
      allow_approval_req=1; shift ;;
    --dry-run)
      dry_run=1; shift ;;
    --prompt|--workspace-strategy|--await|--base-ref|--branch)
      die "unsupported flag '$1' — that belongs to create_threads/t3_thread_launch, NOT delegate_task (use --task/--task-file, --isolation shared|worktree, --mode async|sync)" ;;
    *)
      die "unknown arg '$1' (allowed: --provider, --model, --driver-kind, --options-json, --role, --isolation, --mode, --client-request-id, --title, --task-file, --task, --runtime-mode, --allow-approval-required, --dry-run)" ;;
  esac
done

[ -n "$provider" ] || die "--provider is required"
[ -n "$model" ] || die "--model is required"
[ "$task_set" -eq 1 ] || die "either --task-file <PATH|-> or --task <TEXT> is required"

case "$role" in
  implementation|research|review|design|test|general) ;;
  '') die "--role is required (must be one of: implementation|research|review|design|test|general)" ;;
  *) die "invalid --role '$role' (must be one of: implementation|research|review|design|test|general; do NOT pass 'reviewer' or 'designer')" ;;
esac

case "$isolation" in
  shared|worktree) ;;
  *) die "invalid --isolation '$isolation' (must be shared|worktree)" ;;
esac

case "$mode" in
  async|sync) ;;
  *) die "invalid --mode '$mode' (must be async|sync)" ;;
esac

emit_runtime_mode=""
if [ -n "$runtime_mode" ]; then
  case "$runtime_mode" in
    inherit)
      # Omit runtimeMode so child cleanly inherits parent thread mode.
      emit_runtime_mode=""
      ;;
    approval-required)
      if [ "$allow_approval_req" -ne 1 ]; then
        die "refusing --runtime-mode approval-required (approval-required is NOT a read-only sandbox and blocks read-only commands with approval prompts; omit --runtime-mode to inherit parent mode, or pass --allow-approval-required only on explicit human request)"
      fi
      emit_runtime_mode="approval-required"
      ;;
    auto-accept-edits|auto|full-access)
      emit_runtime_mode="$runtime_mode"
      ;;
    *)
      die "invalid --runtime-mode '$runtime_mode' (must be inherit|approval-required|auto-accept-edits|auto|full-access)"
      ;;
  esac
fi

if [ "$dry_run" -eq 0 ]; then
  if [ -z "${T3_ACP_MCP_NODE:-}" ]; then
    printf 't3-delegate-dispatch: T3_ACP_MCP_NODE is not set — invoke native delegate_task directly or STOP (NEVER substitute create_threads or t3_thread_launch)\n' >&2
    exit 3
  fi
  if [ ! -x "$T3_ACP_MCP_NODE" ]; then
    printf 't3-delegate-dispatch: T3_ACP_MCP_NODE is not executable: %s\n' "$T3_ACP_MCP_NODE" >&2
    exit 3
  fi
  # Programmatic cross-worktree test-gate inheritance: mark active worktree dispatch under git-common-dir
  # ONLY for isolation=worktree so newly spawned child worktrees inherit focused-only before upsert-delegate finishes.
  if [ "$isolation" = "worktree" ]; then
    _disp_dir=$(cd "$(dirname "$0")" && pwd -P)
    _tg_script=""
    if [ -f "$_disp_dir/t3-test-gate.py" ]; then
      _tg_script="$_disp_dir/t3-test-gate.py"
    elif [ -f "$_disp_dir/../../t3-workflow/scripts/t3-test-gate.py" ]; then
      _tg_script="$_disp_dir/../../t3-workflow/scripts/t3-test-gate.py"
    fi
    if [ -n "$_tg_script" ] && command -v python3 >/dev/null 2>&1; then
      python3 -B "$_tg_script" mark-delegate --cwd "$PWD" --role "$role" --client-request-id "$client_req_id" >/dev/null 2>&1 || true
    fi
  fi
fi

command -v perl >/dev/null 2>&1 || die "perl is required"

exec perl -MJSON::PP -MEncode -e '
  use strict;
  use warnings;
  my (
    $provider, $model, $driver_kind, $options_set, $options_json,
    $role, $isolation, $mode, $client_req_id, $title,
    $task_file, $task_text, $emit_rt_mode, $dry_run
  ) = @ARGV;

  sub decode_u8 {
    my ($raw, $label) = @_;
    my $s = eval { Encode::decode("UTF-8", $raw, Encode::FB_CROAK) };
    if ($@ || !defined $s) {
      print STDERR "t3-delegate-dispatch: $label is not valid UTF-8\n";
      exit 2;
    }
    return $s;
  }

  my $task_raw;
  if (length $task_file) {
    if ($task_file eq "-") {
      binmode(STDIN, ":raw");
      local $/;
      $task_raw = <STDIN>;
    } else {
      if (-d $task_file) {
        print STDERR "t3-delegate-dispatch: --task-file is a directory: $task_file\n";
        exit 2;
      }
      open(my $fh, "<:raw", $task_file) or do {
        print STDERR "t3-delegate-dispatch: cannot read --task-file $task_file: $!\n";
        exit 2;
      };
      local $/;
      $task_raw = <$fh>;
      close $fh;
    }
    $task_raw = "" unless defined $task_raw;
  } else {
    $task_raw = $task_text;
  }

  my $task = decode_u8($task_raw, "task");
  if ($task !~ /\S/) {
    print STDERR "t3-delegate-dispatch: task content must not be empty\n";
    exit 2;
  }

  my $target = {
    providerInstanceId => decode_u8($provider, "provider"),
    model              => decode_u8($model, "model"),
  };
  if (length $driver_kind) {
    $target->{driverKind} = decode_u8($driver_kind, "driver-kind");
  }
  if ($options_set eq "1" && length $options_json) {
    my $opt_u8 = decode_u8($options_json, "options-json");
    my $opts = eval { JSON::PP->new->decode($opt_u8) };
    if ($@ || !defined $opts || ref($opts) ne "HASH") {
      print STDERR "t3-delegate-dispatch: --options-json must be a valid JSON object (e.g. {\"reasoningEffort\":\"high\"})\n";
      exit 2;
    }
    $target->{options} = $opts;
  }

  my $payload = {
    task      => $task,
    target    => $target,
    role      => $role,
    isolation => $isolation,
    mode      => $mode,
  };
  if (length $client_req_id) {
    $payload->{clientRequestId} = decode_u8($client_req_id, "client-request-id");
  }
  if (length $title) {
    $payload->{title} = decode_u8($title, "title");
  }
  if (length $emit_rt_mode) {
    $payload->{runtimeMode} = $emit_rt_mode;
  }

  my $json_bytes = JSON::PP->new->utf8->canonical->encode($payload);
  if ($dry_run eq "1") {
    binmode(STDOUT, ":raw");
    print STDOUT $json_bytes, "\n";
    exit 0;
  }

  my $node = $ENV{T3_ACP_MCP_NODE};
  my $ep   = $ENV{T3_ACP_MCP_ENTRYPOINT} // "";
  $ENV{ELECTRON_RUN_AS_NODE} = "1";
  my @cmd = length($ep)
    ? ($node, $ep, "acp-mcp-call", "delegate_task", $json_bytes)
    : ($node, "acp-mcp-call", "delegate_task", $json_bytes);
  exec { $cmd[0] } @cmd or do {
    print STDERR "t3-delegate-dispatch: exec failed for $node: $!\n";
    exit 3;
  };
' -- \
  "$provider" "$model" "$driver_kind" "$options_set" "$options_json" \
  "$role" "$isolation" "$mode" "$client_req_id" "$title" \
  "$task_file" "$task_text" "$emit_runtime_mode" "$dry_run"
