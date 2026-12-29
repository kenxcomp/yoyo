#!/usr/bin/env bash
# t3-autonomous-state.sh — deterministic state machine, full-autonomous decision
# gate (with objective PR readiness checks), decision/pending ledger with mandatory
# availableOptions recording, patrol heartbeat logger, and file-based Chinese closure
# reporter for T3 Code Autonomous / Overnight Mode (t3-workflow v1.5.1).
#
# Stores state OUTSIDE the working tree (never pollutes git status or tree-clean):
#   ${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<project-key>/sessions/<coord-key>.json
#
# Subcommands:
#   path [--scope KEY] [--coordinator ID] [--session ID]
#   status [--scope KEY] [--coordinator ID] [--session ID]
#   show [--scope KEY] [--coordinator ID] [--session ID]
#   enable [--scope KEY] [--coordinator ID] [--coordinator-link LINK]
#          [--target-branch BRANCH] [--allow-merge-targets B1,B2] [--disable-pr-auto-merge]
#          [--interval-ms 3600000] [--note TEXT]
#   bind-schedule --session ID --scheduled-task-id TID [--client-request-id CRID]
#          [--interval-ms MS] [--next-run-at ISO] [--scope KEY] [--coordinator ID]
#   evaluate-risk --session ID (--json STR | --file JSON) [--scope KEY] [--coordinator ID]
#   record-decision --session ID (--json STR | --file JSON) [--scope KEY] [--coordinator ID]
#   record-standing-decision (--json STR | --file JSON) --dedupe-key KEY [--group ID --target-ref REF]
#          (only while no session is active; needs a matching standing rule, see references/standing-rules.md)
#   queue-pending --session ID (--json STR | --file JSON) [--scope KEY] [--coordinator ID]
#   record-patrol --session ID (--json STR | --file JSON) [--scope KEY] [--coordinator ID]
#   patrol-check --group ID --target-ref REF --session ID --lead THREAD [--file JSON|-]
#          (pause, resume or rebind the hourly schedule of a grouped session; prints one JSON answer)
#   resolve-pending --group ID --target-ref REF --session ID --lead THREAD --id PD-001 --evidence TEXT
#   disable [--session ID] [--schedule-cleanup-status deleted|not-found|failed|none]
#          [--schedule-cleanup-note TEXT] [--active-threads-json STR | --active-threads-file FILE]
#          [--scope KEY] [--coordinator ID]
#          (also writes the offline page: HTML_REPORT_FILE, or HTML_REPORT_STATUS=failed without changing the exit code)
#   report [--session ID] [--output FILE | --stdout] [--scope KEY] [--coordinator ID]
#   panel [--session ID | --rules-only] [--group ID] [--target-ref REF] [--coordinator ID] [--scope KEY] --t3-preview
#          (review the session and manage standing rules in a local page; prints its URL as JSON)
#
# enable, bind-schedule, record-decision, queue-pending, record-patrol and disable take --lead THREAD for a grouped
# session: the caller's own thread ID, which must be the live lead. After a lead rotation of the group it is required.
#
# Exit codes:
#   0 = success (or ALLOWED=1)
#   1 = decision disallowed (defer-retry / block-unready-pr / escalate-external-blocker / manual-required)
#   2 = validation, safety, identity, or I/O error (fail-closed)
#
# Compatible with macOS bash 3.2 (set -u) + Perl core JSON::PP + Fcntl::flock.

set -u

SELF_VERSION="1.5.1"
die() { printf 't3-autonomous-state: %s\n' "$*" >&2; exit 2; }
now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

self_path() {
  _sp_d=$(cd "$(dirname "$0")" && pwd -P)
  printf '%s/%s\n' "$_sp_d" "$(basename "$0")"
}

base_state_dir() {
  printf '%s\n' "${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}"
}

sanitize_key_with_hash() {
  perl -MDigest::SHA=sha256_hex -e '
    my ($raw, $fallback) = @ARGV;
    $raw = $fallback unless defined $raw && length $raw;
    my $slug = $raw;
    $slug =~ s/[^A-Za-z0-9._-]+/-/g;
    $slug =~ s/^-+|-+$//g;
    $slug = $fallback unless length $slug;
    $slug = substr($slug, 0, 32);
    my $h = substr(sha256_hex($raw), 0, 12);
    print "${slug}-${h}\n";
  ' -- "$1" "$2"
}

sanitize_coord_key() {
  perl -MDigest::SHA=sha256_hex -e '
    my ($raw) = @ARGV;
    if (!defined $raw || !length $raw || $raw eq "default") {
      print "default\n";
      exit 0;
    }
    my $slug = $raw;
    $slug =~ s/[^A-Za-z0-9._-]+/-/g;
    $slug =~ s/^-+|-+$//g;
    $slug = "coord" unless length $slug;
    $slug = substr($slug, 0, 32);
    my $h = substr(sha256_hex($raw), 0, 10);
    print "${slug}-${h}\n";
  ' -- "${1:-}"
}

validate_session_id_token() {
  perl -e '
    my ($s) = @ARGV;
    exit 1 unless defined $s && $s =~ /\A[A-Za-z0-9][A-Za-z0-9._:-]{3,79}\z/;
    exit 1 if $s =~ /\.\./;
    exit 0;
  ' -- "${1:-}"
}

sanitize_group_ref_digest8() {
  perl -MDigest::SHA=sha256_hex -e '
    my ($raw) = @ARGV;
    exit 1 unless defined $raw && length $raw;
    my $ref = ($raw =~ m{\Arefs/}) ? $raw : "refs/heads/$raw";
    exit 1 unless $ref =~ m{\Arefs/heads/[^\x00\s~^:?*\[]+\z} && $ref !~ /\.\./;
    print "$ref\t" . substr(sha256_hex($ref), 0, 8) . "\n";
  ' -- "${1:-}"
}

lookup_group_target_ref_readonly() {
  _lgt_common="$1"
  _lgt_gid="$2"
  [ -n "$_lgt_common" ] && [ -d "$_lgt_common/t3-project-groups-v1/groups" ] || return 1
  perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($gdir, $gid) = @ARGV;
    opendir my $dh, $gdir or exit 1;
    my @files = sort grep { /\.json\z/ } readdir($dh);
    closedir $dh;
    for my $name (@files) {
      my $f = "$gdir/$name";
      next if -l $f || !-f $f;
      open my $fh, "<:raw", $f or next;
      local $/; my $raw = <$fh>; close $fh;
      my $d = eval { JSON::PP->new->utf8->decode($raw) };
      next unless ref($d) eq "HASH";
      if (($d->{groupId} // "") eq $gid && defined $d->{targetRef} && length $d->{targetRef}) {
        print Encode::encode("UTF-8", $d->{targetRef}), "\n";
        exit 0;
      }
    }
    exit 1;
  ' -- "$_lgt_common/t3-project-groups-v1/groups" "$_lgt_gid"
}

# With "transfers" as the fourth word an active group also gets the number of its ownership changes: `active 2`.
lookup_group_status_readonly() {
  _lgs_common="$1"
  _lgs_gid="$2"
  _lgs_tref="${3:-}"
  _lgs_with="${4:-}"
  [ -n "$_lgs_common" ] && [ -n "$_lgs_gid" ] && [ -d "$_lgs_common/t3-project-groups-v1/groups" ] || return 0
  perl -MJSON::PP -MDigest::SHA=sha256_hex -MEncode -e '
    use strict; use warnings;
    my ($gdir, $gid, $tref_bytes, $with) = @ARGV;
    # Single authoritative slot check: a grouped session is active ONLY if the canonical slot file for
    # (targetRef, optional stream) STILL belongs to this exact groupId with status=active (never
    # reactivated after close + recreate on same slot, C19; supports multi-stream groups, whitespace
    # repo paths via opendir, non-ASCII refs via explicit UTF-8 byte encoding, and O(1) default-slot fast path).
    my $check_slot_file = sub {
      my ($name) = @_;
      my $f = "$gdir/$name";
      return undef if -l $f || !-f $f;
      open my $fh, "<:raw", $f or return undef;
      local $/; my $raw = <$fh>; close $fh;
      my $d = eval { JSON::PP->new->utf8->decode($raw) };
      return undef unless ref($d) eq "HASH";
      return undef unless ($d->{groupId} // "") eq $gid;
      my $gtref = (defined $d->{targetRef} && !ref($d->{targetRef})) ? $d->{targetRef} : "";
      my $gtref_bytes = Encode::encode("UTF-8", $gtref);
      if (defined $tref_bytes && length $tref_bytes && $gtref_bytes ne $tref_bytes) {
        return "closed";
      }
      my $stream = (defined $d->{stream} && !ref($d->{stream})) ? $d->{stream} : "";
      my $stream_bytes = Encode::encode("UTF-8", lc($stream));
      my $want = length($stream_bytes)
        ? sha256_hex($gtref_bytes . "\0" . $stream_bytes) . ".json"
        : sha256_hex($gtref_bytes) . ".json";
      return "closed" if $name ne $want;
      return "closed" unless ($d->{status} // "active") eq "active";
      return "active" unless $with eq "transfers";
      return "active " . (ref($d->{previousLeads}) eq "ARRAY" ? scalar(@{$d->{previousLeads}}) : 0);
    };
    my $def_name = "";
    if (defined $tref_bytes && length $tref_bytes) {
      $def_name = sha256_hex($tref_bytes) . ".json";
      my $fast = $check_slot_file->($def_name);
      if (defined $fast) {
        print "$fast\n";
        exit 0;
      }
    }
    opendir my $dh, $gdir or do { print "closed\n"; exit 0; };
    my @files = sort grep { /\.json\z/ } readdir($dh);
    closedir $dh;
    for my $name (@files) {
      next if length($def_name) && $name eq $def_name;
      my $res = $check_slot_file->($name);
      if (defined $res) {
        print "$res\n";
        exit 0;
      }
    }
    print "closed\n";
  ' -- "$_lgs_common/t3-project-groups-v1/groups" "$_lgs_gid" "$_lgs_tref" "$_lgs_with"
}

# Refuse a session write that does not come from the live lead of the group. Each writer calls this before and, because
# the script then starts again under the session lock, also while it holds the lock that an accepted lead rotation takes.
# A wrong --lead is always refused. A missing one only for a group that had a rotation, so all other calls stay valid.
require_live_lead() {
  if [ -z "$RESOLVED_GROUP_ID" ]; then
    [ "$LEAD_GIVEN" -eq 0 ] || die "--lead needs the session of a project group; this session has none"
    return 0
  fi
  _rll_dir="$GIT_COMMON_DIR/t3-project-groups-v1/groups"
  _rll_row=""
  if [ -n "$GIT_COMMON_DIR" ] && [ -d "$_rll_dir" ]; then
    _rll_row=$(perl -MJSON::PP -MEncode -e '
      use strict; use warnings;
      my ($gdir, $gid) = @ARGV;
      opendir(my $dh, $gdir) or exit 1;
      for my $f (map { "$gdir/$_" } sort grep { /\.json\z/ } readdir($dh)) {
        next if -l $f || !-f $f;
        open(my $fh, "<:raw", $f) or next;
        local $/; my $raw = <$fh>; close $fh;
        my $d = eval { JSON::PP->new->utf8->decode($raw) };
        next unless ref($d) eq "HASH" && ($d->{groupId} // "") eq $gid;
        my $c = $d->{leadContinuity};
        print ref($c) eq "HASH" && $c->{identityRequired} ? "1:" : "0:", Encode::encode("UTF-8", $d->{leadThreadId} // "");
        exit 0;
      }
    ' -- "$_rll_dir" "$RESOLVED_GROUP_ID") || die "cannot read project group $RESOLVED_GROUP_ID to check --lead"
  fi
  if [ "$LEAD_GIVEN" -eq 0 ]; then
    case "$_rll_row" in
      1:*) die "project group $RESOLVED_GROUP_ID had a lead rotation; pass --lead with the thread ID of its live lead" ;;
    esac
  elif [ -z "$LEAD_ARG" ] || [ "${_rll_row#?:}" != "$LEAD_ARG" ]; then
    die "--lead is not the live lead of project group $RESOLVED_GROUP_ID"
  fi
}

load_standing_lib() {
  _lsl_file="$(dirname "$(self_path)")/t3-standing-lib.sh"
  [ -f "$_lsl_file" ] && . "$_lsl_file"
}

# Resolve project root directory under base_state_dir() WITHOUT creating any files.
resolve_project_context() {
  _rpc_scope="${1:-}"
  BASE_DIR=$(base_state_dir)
  GIT_COMMON_DIR=""
  WORKTREE_COORD_HINT=""
  WORKTREE_GROUP_HINT=""
  WORKTREE_TARGET_REF_HINT=""
  if [ -n "$_rpc_scope" ]; then
    SCOPE_LABEL="$_rpc_scope"
    PROJECT_KEY=$(sanitize_key_with_hash "scope:$_rpc_scope" "scope")
  elif git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    _cg=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _cg=""
    if [ -z "$_cg" ]; then
      _cg=$(git rev-parse --git-common-dir 2>/dev/null) || die "cannot resolve git common dir"
      case "$_cg" in /*) ;; *) _cg="$(pwd -P)/$_cg" ;; esac
    fi
    GIT_COMMON_DIR=$(cd "$_cg" && pwd -P) || die "cannot resolve canonical git common dir"
    _parent=$(basename "$(dirname "$GIT_COMMON_DIR")")
    if [ -z "$_parent" ] || [ "$_parent" = "/" ]; then _parent="repo"; fi
    SCOPE_LABEL="$_parent"
    PROJECT_KEY=$(sanitize_key_with_hash "$GIT_COMMON_DIR" "repo")
    # Read-only hint: check worktree-private t3-workflow-state.json for coordinatorThreadId and grouped _routing.groupId
    _gdir=$(git rev-parse --git-dir 2>/dev/null) || _gdir=""
    if [ -n "$_gdir" ]; then
      case "$_gdir" in /*) ;; *) _gdir="$(pwd -P)/$_gdir" ;; esac
      if [ -f "$_gdir/t3-workflow-state.json" ] && [ ! -L "$_gdir/t3-workflow-state.json" ]; then
        _wt_hints=$(perl -MJSON::PP -e '
          my ($f) = @ARGV;
          open(my $fh, "<:raw", $f) or exit 0;
          local $/; my $raw = <$fh>; close $fh;
          my $d = eval { JSON::PP->new->utf8->decode($raw) };
          exit 0 unless ref($d) eq "HASH" && ref($d->{taskMeta}) eq "HASH";
          my $m = $d->{taskMeta};
          my $c = $m->{coordinatorThreadId};
          my $r = (ref($m->{modelConfig}) eq "HASH" && ref($m->{modelConfig}{_routing}) eq "HASH") ? $m->{modelConfig}{_routing} : {};
          my $g = $r->{groupId};
          my $tb = $m->{targetBranch};
          print "C=$c\n" if defined $c && !ref($c) && length($c);
          print "G=$g\n" if defined $g && !ref($g) && length($g);
          print "T=$tb\n" if defined $tb && !ref($tb) && length($tb);
        ' -- "$_gdir/t3-workflow-state.json" 2>/dev/null || true)
        WORKTREE_COORD_HINT=$(printf '%s\n' "$_wt_hints" | sed -n 's/^C=//p' | head -n 1)
        WORKTREE_GROUP_HINT=$(printf '%s\n' "$_wt_hints" | sed -n 's/^G=//p' | head -n 1)
        WORKTREE_TARGET_REF_HINT=$(printf '%s\n' "$_wt_hints" | sed -n 's/^T=//p' | head -n 1)
      fi
    fi
  else
    _cwd=$(pwd -P)
    SCOPE_LABEL=$(basename "$_cwd")
    [ -n "$SCOPE_LABEL" ] || SCOPE_LABEL="workspace"
    PROJECT_KEY=$(sanitize_key_with_hash "cwd:$_cwd" "workspace")
  fi
  PROJECT_DIR="$BASE_DIR/$PROJECT_KEY"
  SESSIONS_DIR="$PROJECT_DIR/sessions"
  GROUPS_SESSIONS_DIR="$PROJECT_DIR/groups"
  ARCHIVE_DIR="$PROJECT_DIR/archive"
  REPORTS_DIR="$PROJECT_DIR/reports"
}

# Read-only discovery of target session file given optional coordinator, session id, group id, and target ref.
# Sets: RESOLVED_COORD_KEY, RESOLVED_STATE_FILE, RESOLVED_LOCK_FILE, RESOLVED_ARCHIVE_FILE,
#       RESOLVED_GROUP_ID, RESOLVED_TARGET_REF, DISCOVERY_AMBIGUOUS (0|1), DISCOVERY_ACTIVE_LIST
discover_session_target() {
  _dst_coord="${1:-}"
  _dst_sess="${2:-}"
  _dst_mode="${3:-read}" # read | write-existing | enable
  _dst_group="${4:-}"
  _dst_tref="${5:-}"

  RESOLVED_COORD_KEY=""
  RESOLVED_STATE_FILE=""
  RESOLVED_LOCK_FILE=""
  RESOLVED_ARCHIVE_FILE=""
  RESOLVED_GROUP_ID=""
  RESOLVED_TARGET_REF=""
  DISCOVERY_AMBIGUOUS=0
  DISCOVERY_ACTIVE_LIST=""

  # I-8 / C10: Explicit-selector-first precedence!
  # 1) Explicit --group -> strict grouped path (never repo-wide fallback)
  # 2) Explicit --coordinator (without --group) -> legacy coordinator path (never hijacked by worktree hint)
  # 3) Explicit --session (without --group) -> exact scan of sessions/*.json + groups/*.json + archive/
  # 4) Worktree group hint (ONLY when no explicit --group / --coordinator / --session was supplied)
  # 5) Legacy auto-discover
  _eff_group="$_dst_group"
  if [ -z "$_eff_group" ] && [ -z "$_dst_coord" ] && [ -z "$_dst_sess" ] && [ -n "$WORKTREE_GROUP_HINT" ]; then
    _eff_group="$WORKTREE_GROUP_HINT"
  fi
  if [ -n "$_eff_group" ]; then
    _raw_ref="$_dst_tref"
    [ -n "$_raw_ref" ] || _raw_ref="$TARGET_BRANCH_ARG"
    if [ -z "$_raw_ref" ] && [ -z "$_dst_group" ]; then
      _raw_ref="$WORKTREE_TARGET_REF_HINT"
    fi
    if [ -z "$_raw_ref" ] && [ -n "$GIT_COMMON_DIR" ]; then
      _raw_ref=$(lookup_group_target_ref_readonly "$GIT_COMMON_DIR" "$_eff_group" 2>/dev/null || true)
    fi
    if [ -z "$_raw_ref" ] && [ -n "$WORKTREE_TARGET_REF_HINT" ] && [ "$_eff_group" = "$WORKTREE_GROUP_HINT" ]; then
      _raw_ref="$WORKTREE_TARGET_REF_HINT"
    fi
    if [ -z "$_raw_ref" ]; then
      if [ "$_dst_mode" = "enable" ] || [ "$_dst_mode" = "write-existing" ]; then
        die "grouped autonomous operation requires --target-ref or --target-branch for group $_eff_group"
      fi
      RESOLVED_GROUP_ID="$_eff_group"
      RESOLVED_COORD_KEY="${_eff_group}-missingref"
      RESOLVED_STATE_FILE="$GROUPS_SESSIONS_DIR/${RESOLVED_COORD_KEY}.json"
      RESOLVED_LOCK_FILE="$GROUPS_SESSIONS_DIR/${RESOLVED_COORD_KEY}.lock"
      return 0
    fi
    _norm_pair=$(sanitize_group_ref_digest8 "$_raw_ref") || die "invalid --target-ref '$_raw_ref'"
    RESOLVED_TARGET_REF=$(printf '%s' "$_norm_pair" | cut -f1)
    _ref_dig8=$(printf '%s' "$_norm_pair" | cut -f2)
    RESOLVED_GROUP_ID="$_eff_group"
    RESOLVED_COORD_KEY="${_eff_group}-${_ref_dig8}"
    RESOLVED_STATE_FILE="$GROUPS_SESSIONS_DIR/${RESOLVED_COORD_KEY}.json"
    RESOLVED_LOCK_FILE="$GROUPS_SESSIONS_DIR/${RESOLVED_COORD_KEY}.lock"
    if [ -n "$_dst_sess" ] && [ -f "$ARCHIVE_DIR/$_dst_sess.json" ] && [ ! -L "$ARCHIVE_DIR/$_dst_sess.json" ]; then
      RESOLVED_ARCHIVE_FILE="$ARCHIVE_DIR/$_dst_sess.json"
    fi
    return 0
  fi

  if [ -n "$_dst_coord" ]; then
    RESOLVED_COORD_KEY=$(sanitize_coord_key "$_dst_coord")
    RESOLVED_STATE_FILE="$SESSIONS_DIR/$RESOLVED_COORD_KEY.json"
    RESOLVED_LOCK_FILE="$SESSIONS_DIR/$RESOLVED_COORD_KEY.lock"
    if [ -n "$_dst_sess" ] && [ -f "$ARCHIVE_DIR/$_dst_sess.json" ] && [ ! -L "$ARCHIVE_DIR/$_dst_sess.json" ]; then
      RESOLVED_ARCHIVE_FILE="$ARCHIVE_DIR/$_dst_sess.json"
    fi
    return 0
  fi

  if [ "$_dst_mode" = "enable" ]; then
    if [ -n "$WORKTREE_COORD_HINT" ]; then
      RESOLVED_COORD_KEY=$(sanitize_coord_key "$WORKTREE_COORD_HINT")
    else
      RESOLVED_COORD_KEY="default"
    fi
    RESOLVED_STATE_FILE="$SESSIONS_DIR/$RESOLVED_COORD_KEY.json"
    RESOLVED_LOCK_FILE="$SESSIONS_DIR/$RESOLVED_COORD_KEY.lock"
    return 0
  fi

  # Normalize any explicit --target-ref / --target-branch even when --group is omitted (C10).
  _explicit_ref_raw="$_dst_tref"
  [ -n "$_explicit_ref_raw" ] || _explicit_ref_raw="$TARGET_BRANCH_ARG"
  _explicit_norm_ref=""
  if [ -n "$_explicit_ref_raw" ]; then
    _norm_pair=$(sanitize_group_ref_digest8 "$_explicit_ref_raw") || die "invalid --target-ref '$_explicit_ref_raw'"
    _explicit_norm_ref=$(printf '%s' "$_norm_pair" | cut -f1)
  fi

  # Auto-discover without creating any files.
  _disc=$(perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($sdir, $gdir, $adir, $want_sess, $hint_coord, $want_tref) = @ARGV;
    my $want_tref_u = length($want_tref) ? Encode::decode("UTF-8", $want_tref) : "";
    my $list_json = sub {
      my ($dir) = @_;
      return () unless defined $dir && length($dir) && -d $dir;
      opendir(my $dh, $dir) or return ();
      my @names = sort grep { /\.json\z/ && $_ ne "." && $_ ne ".." } readdir($dh);
      closedir($dh);
      return map { "$dir/$_" } @names;
    };
    my @files = $list_json->($sdir);
    my (@active, @all, $sess_match, $hint_match);
    for my $f (@files) {
      next if -l $f || !-f $f;
      open(my $fh, "<:raw", $f) or next;
      local $/; my $raw = <$fh>; close $fh;
      my $d = eval { JSON::PP->new->utf8->decode($raw) };
      next unless ref($d) eq "HASH";
      my $ck = $d->{coordinatorKey} // "";
      my $cid = $d->{coordinatorThreadId} // "";
      my $sid = $d->{sessionId} // "";
      my $en = $d->{enabled} ? 1 : 0;
      my $upd = $d->{updatedAt} // "";
      my $rec = { file => $f, ck => $ck, cid => $cid, sid => $sid, en => $en, upd => $upd, lock => "$sdir/$ck.lock", gid => "", tref => "" };
      push @all, $rec;
      push @active, $rec if $en;
      if (length($want_sess) && $sid eq $want_sess) {
        $sess_match = $rec;
      }
      if (length($hint_coord) && $cid eq $hint_coord && $en) {
        $hint_match = $rec;
      }
    }
    # C9 + C10: Explicit --session without --group also resolves grouped sessions in groups/*.json
    # while enforcing any caller-supplied --target-ref / --target-branch constraint.
    if (length($want_sess) && !$sess_match && -d $gdir) {
      for my $gf ($list_json->($gdir)) {
        next if -l $gf || !-f $gf;
        open(my $fh, "<:raw", $gf) or next;
        local $/; my $raw = <$fh>; close $fh;
        my $d = eval { JSON::PP->new->utf8->decode($raw) };
        next unless ref($d) eq "HASH";
        next unless ($d->{sessionId} // "") eq $want_sess;
        (my $lf = $gf) =~ s/\.json\z/.lock/;
        my $stored_tref = $d->{targetRef} // "";
        if (length($want_tref_u) && $stored_tref ne $want_tref_u) {
          print "MISMATCH=1\n";
          print "CK=" . ($d->{coordinatorKey} // "") . "\n";
          print "SF=$gdir/target-mismatch.json\n";
          print "LF=$gdir/target-mismatch.lock\n";
          print "GID=" . ($d->{groupId} // "") . "\n";
          print "TREF=$want_tref\n";
          exit 0;
        }
        $sess_match = {
          file => $gf,
          ck => ($d->{coordinatorKey} // ""),
          lock => $lf,
          gid => ($d->{groupId} // ""),
          tref => Encode::encode("UTF-8", $stored_tref),
        };
        last;
      }
    }
    if (length($want_sess)) {
      if ($sess_match) {
        print "CK=$sess_match->{ck}\n";
        print "SF=$sess_match->{file}\n";
        print "LF=$sess_match->{lock}\n";
        print "GID=$sess_match->{gid}\n" if length($sess_match->{gid});
        print "TREF=" . (length($want_tref) ? $want_tref : $sess_match->{tref}) . "\n"
          if length($want_tref) || length($sess_match->{tref});
        exit 0;
      }
      my $af = "$adir/$want_sess.json";
      if (-f $af && !-l $af) {
        print "AF=$af\n";
        print "TREF=$want_tref\n" if length($want_tref);
        exit 0;
      }
      print "CK=default\nSF=$sdir/default.json\nLF=$sdir/default.lock\n";
      print "TREF=$want_tref\n" if length($want_tref);
      exit 0;
    }
    if ($hint_match) {
      print "CK=$hint_match->{ck}\nSF=$hint_match->{file}\nLF=$hint_match->{lock}\n";
      exit 0;
    }
    if (@active == 1) {
      print "CK=$active[0]{ck}\nSF=$active[0]{file}\nLF=$active[0]{lock}\n";
      exit 0;
    }
    if (@active > 1) {
      my $list = join(",", map { ($_->{cid} || $_->{ck}) . ":" . $_->{sid} } @active);
      print "AMBIG=1\nLIST=$list\n";
      exit 0;
    }
    if (@all > 0) {
      @all = sort { $b->{upd} cmp $a->{upd} } @all;
      print "CK=$all[0]{ck}\nSF=$all[0]{file}\nLF=$all[0]{lock}\n";
      exit 0;
    }
    print "CK=default\nSF=$sdir/default.json\nLF=$sdir/default.lock\n";
  ' -- "$SESSIONS_DIR" "$GROUPS_SESSIONS_DIR" "$ARCHIVE_DIR" "$_dst_sess" "$WORKTREE_COORD_HINT" "$_explicit_norm_ref")

  _amb=$(printf '%s\n' "$_disc" | sed -n 's/^AMBIG=//p' | head -n 1)
  if [ "$_amb" = "1" ]; then
    DISCOVERY_AMBIGUOUS=1
    DISCOVERY_ACTIVE_LIST=$(printf '%s\n' "$_disc" | sed -n 's/^LIST=//p' | head -n 1)
    return 0
  fi
  _mis=$(printf '%s\n' "$_disc" | sed -n 's/^MISMATCH=//p' | head -n 1)
  if [ "$_mis" = "1" ] && [ "$_dst_mode" = "write-existing" ]; then
    die "targetRef mismatch for session $_dst_sess (requested $_explicit_norm_ref)"
  fi
  RESOLVED_COORD_KEY=$(printf '%s\n' "$_disc" | sed -n 's/^CK=//p' | head -n 1)
  RESOLVED_STATE_FILE=$(printf '%s\n' "$_disc" | sed -n 's/^SF=//p' | head -n 1)
  RESOLVED_LOCK_FILE=$(printf '%s\n' "$_disc" | sed -n 's/^LF=//p' | head -n 1)
  RESOLVED_ARCHIVE_FILE=$(printf '%s\n' "$_disc" | sed -n 's/^AF=//p' | head -n 1)
  RESOLVED_GROUP_ID=$(printf '%s\n' "$_disc" | sed -n 's/^GID=//p' | head -n 1)
  RESOLVED_TARGET_REF=$(printf '%s\n' "$_disc" | sed -n 's/^TREF=//p' | head -n 1)
  if [ -z "$RESOLVED_LOCK_FILE" ] && [ -n "$RESOLVED_COORD_KEY" ]; then
    RESOLVED_LOCK_FILE="$SESSIONS_DIR/$RESOLVED_COORD_KEY.lock"
  fi
}

# Standing authorization takes the same lock, so enable cannot slip between its owner check and its receipt.
# The lock is an flock on the project directory itself (fd 8): nothing is created and the state root is irrelevant.
with_project_enable_lock() {
  _wpl_dir="$1"; shift
  exec perl -MFcntl=:flock,O_RDONLY,F_SETFD -MPOSIX=dup2 -MTime::HiRes=sleep,time -e '
    my $dir = shift @ARGV;
    my $stop = sub { print STDERR "t3-autonomous-state: project enable lock: $_[0]\n"; exit 2 };
    sysopen(my $d, $dir, O_RDONLY) or $stop->("cannot open $dir: $!");
    -d $d or $stop->("not a directory: $dir");
    my $end = time + 5;
    until (flock($d, LOCK_EX | LOCK_NB)) {
      $stop->("flock failed: $!") unless $!{EWOULDBLOCK} || $!{EINTR};
      $stop->("busy, retry after the active operation") if time >= $end;
      sleep 0.05;
    }
    if (fileno($d) != 8) { defined POSIX::dup2(fileno($d), 8) or $stop->("dup2: $!") }
    open(my $eight, "<&=", 8) or $stop->("fd 8: $!");
    defined fcntl($eight, F_SETFD, 0) or $stop->("fcntl(F_SETFD): $!");
    $ENV{T3_PROJECT_ENABLE_HELD} = $dir;
    exec @ARGV or $stop->("exec: $!");
  ' -- "$_wpl_dir" bash "$(self_path)" "$@"
}

# An inherited environment variable is not proof: fd 8 must be this directory and must hold the lock.
project_enable_held() {
  perl -MFcntl=:flock -e '
    open(my $h, "<&=", 8) or exit 1;
    my @have = stat($h); my @want = stat($ARGV[0]);
    exit((@have && @want && $have[0] == $want[0] && $have[1] == $want[1] && flock($h, LOCK_EX | LOCK_NB)) ? 0 : 1);
  ' -- "$1"
}

with_session_lock() {
  _wsl_lock="$1"; shift
  _wsl_dir=$(dirname "$_wsl_lock")
  mkdir -p -m 0700 "$_wsl_dir" || die "cannot create $_wsl_dir"
  chmod 0700 "$_wsl_dir" 2>/dev/null || true
  # mkdir -p applies 0700 only to the last directory, so the project directory would keep the umask mode.
  if [ -O "$PROJECT_DIR" ] && [ ! -L "$PROJECT_DIR" ]; then chmod 0700 "$PROJECT_DIR" 2>/dev/null || true; fi
  [ ! -L "$_wsl_lock" ] || die "refusing symlink lockfile: $_wsl_lock"
  [ ! -d "$_wsl_lock" ] || die "refusing directory lockfile: $_wsl_lock"
  exec perl -MFcntl=:flock,O_RDWR,O_CREAT,F_SETFD -MPOSIX=dup2 -e '
    my $lf = shift @ARGV;
    my $o_nofollow = eval { Fcntl::O_NOFOLLOW() } || 0;
    if (-l $lf || -d $lf) { print STDERR "t3-autonomous-state: refusing symlink/directory lockfile $lf\n"; exit 2; }
    sysopen(my $l, $lf, O_RDWR | O_CREAT | $o_nofollow, 0600)
      or do { print STDERR "t3-autonomous-state: cannot open lock $lf: $!\n"; exit 2 };
    if (!-f $l) { close $l; print STDERR "t3-autonomous-state: lockfile is not a regular file: $lf\n"; exit 2; }
    flock($l, LOCK_EX) or do { print STDERR "t3-autonomous-state: flock failed on $lf: $!\n"; exit 2 };
    if (fileno($l) != 9) { defined POSIX::dup2(fileno($l), 9) or do { print STDERR "t3-autonomous-state: dup2: $!\n"; exit 2 } }
    open(my $nine, "+<&=", 9) or do { print STDERR "t3-autonomous-state: fd 9: $!\n"; exit 2 };
    defined fcntl($nine, F_SETFD, 0) or do { print STDERR "t3-autonomous-state: fcntl(F_SETFD): $!\n"; exit 2 };
    $ENV{T3_AUTO_LOCK_HELD} = 1;
    exec @ARGV or do { print STDERR "t3-autonomous-state: exec: $!\n"; exit 2 };
  ' -- "$_wsl_lock" bash "$(self_path)" "$@"
}

read_json_input_to_file() {
  _rji_src="$1"; _rji_inline="$2"; _rji_dst="$3"
  if [ -n "$_rji_src" ] && [ -n "$_rji_inline" ]; then
    die "pass either --file or --json, not both"
  fi
  if [ -n "$_rji_src" ]; then
    [ -f "$_rji_src" ] && [ ! -L "$_rji_src" ] || die "input file not found or symlink: $_rji_src"
    cat < "$_rji_src" > "$_rji_dst" || die "cannot read $_rji_src"
  elif [ -n "$_rji_inline" ]; then
    printf '%s\n' "$_rji_inline" > "$_rji_dst" || die "cannot write temp json"
  else
    cat > "$_rji_dst" || die "cannot read JSON from stdin"
  fi
}

# Core Perl engine: strict typed JSON parser (rejects duplicate keys & invalid UTF-8),
# deterministic fail-closed risk classifier, atomic O_EXCL + rename persistence,
# and structured Chinese closure report generator.
run_auto_perl() {
  perl -MJSON::PP -MEncode -MDigest::SHA=sha256_hex -MFcntl=O_RDONLY,O_WRONLY,O_CREAT,O_EXCL -MFile::Basename=dirname -MFile::Path=make_path -e '
    use strict; use warnings; use utf8;
    binmode(STDOUT, ":raw");
    binmode(STDERR, ":raw");
    my $op = shift @ARGV;
    my $O_NOFOLLOW = eval { Fcntl::O_NOFOLLOW() } || 0;
    my $J = JSON::PP->new->utf8->canonical->pretty;

    my $dec_utf8 = sub {
      my ($b) = @_;
      return "" unless defined $b;
      my $u = eval { Encode::decode("UTF-8", $b, Encode::FB_CROAK | Encode::LEAVE_SRC) };
      return (defined($u) && !$@) ? $u : Encode::decode("UTF-8", $b);
    };
    sub out_line {
      my ($line) = @_;
      print STDOUT Encode::encode("UTF-8", $line) . "\n";
    }
    sub fail2 {
      my ($msg) = @_;
      $msg =~ s/\r?\n\z//;
      print STDERR Encode::encode("UTF-8", "t3-autonomous-state: $msg\n");
      exit 2;
    }

    my $parse_typed_json = sub {
      my ($raw, $label) = @_;
      my $src = eval { Encode::decode("UTF-8", $raw, Encode::FB_CROAK | Encode::LEAVE_SRC) };
      fail2("invalid UTF-8 JSON in $label") if $@ || !defined $src;
      my ($pos, $len) = (0, length($src));
      my $skip = sub { $pos++ while $pos < $len && substr($src, $pos, 1) =~ /[ \t\r\n]/; };
      my ($p_str, $p_val);
      $p_str = sub {
        substr($src, $pos, 1) eq "\"" or fail2("expected string in $label");
        $pos++; my $s = "";
        while ($pos < $len) {
          my $c = substr($src, $pos, 1);
          if ($c eq "\"") { $pos++; return ["str", $s]; }
          if ($c eq "\\") {
            $pos++; $pos < $len or fail2("unterminated escape in $label");
            my $e = substr($src, $pos++, 1);
            if    ($e eq "\"") { $s .= "\""; } elsif ($e eq "\\") { $s .= "\\"; }
            elsif ($e eq "/")  { $s .= "/"; }  elsif ($e eq "b")  { $s .= "\b"; }
            elsif ($e eq "f")  { $s .= "\f"; } elsif ($e eq "n")  { $s .= "\n"; }
            elsif ($e eq "r")  { $s .= "\r"; } elsif ($e eq "t")  { $s .= "\t"; }
            elsif ($e eq "u") {
              $pos + 4 <= $len or fail2("truncated \\u in $label");
              my $hx = substr($src, $pos, 4); $hx =~ /\A[0-9a-fA-F]{4}\z/ or fail2("bad \\u in $label");
              $pos += 4; my $cp = hex($hx);
              if ($cp >= 0xD800 && $cp <= 0xDBFF) {
                ($pos + 6 <= $len && substr($src, $pos, 2) eq "\\u") or fail2("bad surrogate in $label");
                my $hx2 = substr($src, $pos + 2, 4); $hx2 =~ /\A[0-9a-fA-F]{4}\z/ or fail2("bad surrogate in $label");
                my $cp2 = hex($hx2); ($cp2 >= 0xDC00 && $cp2 <= 0xDFFF) or fail2("bad surrogate in $label");
                $pos += 6; $cp = 0x10000 + (($cp - 0xD800) << 10) + ($cp2 - 0xDC00);
              } elsif ($cp >= 0xDC00 && $cp <= 0xDFFF) { fail2("unpaired low surrogate in $label"); }
              $s .= chr($cp);
            } else { fail2("invalid escape \\$e in $label"); }
          } else {
            fail2("unescaped control char in $label") if ord($c) < 0x20;
            $s .= $c; $pos++;
          }
        }
        fail2("unterminated string in $label");
      };
      $p_val = sub {
        $skip->(); $pos < $len or fail2("unexpected EOF in $label");
        my $c = substr($src, $pos, 1);
        return $p_str->() if $c eq "\"";
        if ($c eq "{") {
          $pos++; my %o; $skip->();
          if ($pos < $len && substr($src, $pos, 1) eq "}") { $pos++; return ["obj", \%o]; }
          while (1) {
            $skip->();
            ($pos < $len && substr($src, $pos, 1) eq "\"") or fail2("expected key in $label");
            my $k = $p_str->()->[1];
            fail2("duplicate JSON key '\''$k'\'' in $label") if exists $o{$k};
            $skip->(); ($pos < $len && substr($src, $pos, 1) eq ":") or fail2("expected : in $label");
            $pos++; $o{$k} = $p_val->();
            $skip->(); $pos < $len or fail2("unterminated object in $label");
            my $sep = substr($src, $pos, 1);
            if ($sep eq "}") { $pos++; return ["obj", \%o]; }
            $sep eq "," or fail2("expected , or } in $label"); $pos++;
          }
        }
        if ($c eq "[") {
          $pos++; my @a; $skip->();
          if ($pos < $len && substr($src, $pos, 1) eq "]") { $pos++; return ["arr", \@a]; }
          while (1) {
            push @a, $p_val->();
            $skip->(); $pos < $len or fail2("unterminated array in $label");
            my $sep = substr($src, $pos, 1);
            if ($sep eq "]") { $pos++; return ["arr", \@a]; }
            $sep eq "," or fail2("expected , or ] in $label"); $pos++;
          }
        }
        if (substr($src, $pos, 4) eq "true")  { $pos += 4; return ["bool", 1]; }
        if (substr($src, $pos, 5) eq "false") { $pos += 5; return ["bool", 0]; }
        if (substr($src, $pos, 4) eq "null")  { $pos += 4; return ["null", undef]; }
        my $rest = substr($src, $pos);
        if ($rest =~ /\A(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)/) {
          $pos += length($1);
          return ["num", $1];
        }
        fail2("invalid JSON token in $label");
      };
      my $root = $p_val->();
      $skip->();
      fail2("trailing data in $label") if $pos < $len;
      return $root;
    };

    my $ast_to_plain;
    $ast_to_plain = sub {
      my ($n) = @_;
      my $t = $n->[0];
      return $n->[1] if $t eq "str";
      if ($t eq "num") {
        my $raw = $n->[1];
        if ($raw =~ /[.eE]/) {
          my $v = 0.0 + $raw;
          fail2("non-finite JSON number '\''$raw'\''")
            if $v != $v || $v == 9**9**9 || $v == -(9**9**9) || "$v" =~ /inf|nan/i;
          return $v;
        }
        fail2("integer out of safe 64-bit range: '\''$raw'\''") if $raw =~ /\A-?[0-9]{19,}\z/;
        return int($raw);
      }
      return $n->[1] ? JSON::PP::true : JSON::PP::false if $t eq "bool";
      return undef if $t eq "null";
      return [ map { $ast_to_plain->($_) } @{$n->[1]} ] if $t eq "arr";
      return { map { $_ => $ast_to_plain->($n->[1]{$_}) } keys %{$n->[1]} } if $t eq "obj";
      fail2("internal AST node error");
    };

    my $read_typed_file = sub {
      my ($f, $label) = @_;
      fail2("refusing symlink $f") if -l $f;
      sysopen(my $fh, $f, O_RDONLY | $O_NOFOLLOW) or fail2("cannot open $label ($f): $!");
      if (!-f $fh) { close $fh; fail2("$label is not a regular file: $f"); }
      binmode($fh, ":raw");
      local $/; my $raw = <$fh>;
      close $fh or fail2("cannot close $label ($f): $!");
      return $parse_typed_json->(defined $raw ? $raw : "", $label);
    };

    my $write_bytes_atomically = sub {
      my ($dst, $bytes) = @_;
      fail2("refusing symlink/directory target $dst") if -l $dst || -d $dst;
      my $dir = dirname($dst);
      make_path($dir, { mode => 0700 }) unless -d $dir;
      my ($tmp, $oh);
      for (1 .. 32) {
        my $rnd = sprintf("%08x%08x", int(rand(0xFFFFFFFF)), int(rand(0xFFFFFFFF)));
        my $cand = "$dir/.t3-autonomous.$$.$rnd.tmp";
        if (sysopen($oh, $cand, O_WRONLY | O_CREAT | O_EXCL | $O_NOFOLLOW, 0600)) {
          $tmp = $cand; last;
        }
        $oh = undef;
      }
      fail2("cannot create exclusive temp file in $dir") unless defined $tmp && $oh;
      binmode($oh, ":raw");
      if (!print $oh $bytes) { close $oh; unlink $tmp; fail2("write failed: $tmp"); }
      if (!close $oh) { unlink $tmp; fail2("close failed: $tmp"); }
      if (-l $dst || -d $dst) { unlink $tmp; fail2("refusing symlink/directory target $dst"); }
      if (!rename($tmp, $dst)) { unlink $tmp; fail2("atomic rename to $dst failed: $!"); }
    };

    my $commit_plain_atomically = sub {
      my ($dst, $plain) = @_;
      $write_bytes_atomically->($dst, $J->encode($plain));
    };

    my $req_str = sub {
      my ($n, $w) = @_;
      fail2("$w must be a JSON string") unless defined($n) && $n->[0] eq "str";
      return $n->[1];
    };
    my $req_nonempty_str = sub {
      my ($n, $w) = @_;
      my $s = $req_str->($n, $w);
      my $t = $s; $t =~ s/^\s+|\s+$//g;
      fail2("$w must be a non-empty string") unless length($t);
      return $s;
    };
    my $opt_str = sub {
      my ($h, $k, $w) = @_;
      return "" unless exists $h->{$k};
      return $req_str->($h->{$k}, "$w.$k");
    };
    my $req_bool = sub {
      my ($n, $w) = @_;
      fail2("$w must be a JSON boolean") unless defined($n) && $n->[0] eq "bool";
      return $n->[1] ? 1 : 0;
    };
    my $opt_bool = sub {
      my ($h, $k, $w, $def) = @_;
      return $def unless exists $h->{$k};
      return $req_bool->($h->{$k}, "$w.$k");
    };
    my $req_uint = sub {
      my ($n, $w) = @_;
      fail2("$w must be a non-negative integer") unless defined($n) && $n->[0] eq "num" && $n->[1] =~ /\A(?:0|[1-9][0-9]*)\z/;
      return int($n->[1]);
    };
    my $req_str_arr = sub {
      my ($n, $w) = @_;
      fail2("$w must be an array of strings") unless defined($n) && $n->[0] eq "arr";
      my @out;
      for my $i (0 .. $#{$n->[1]}) { push @out, $req_str->($n->[1][$i], "${w}[$i]"); }
      return \@out;
    };
    my $req_nonempty_str_arr = sub {
      my ($n, $w) = @_;
      fail2("$w must be a non-empty array of strings") unless defined($n) && $n->[0] eq "arr";
      my @out;
      for my $i (0 .. $#{$n->[1]}) {
        push @out, $req_nonempty_str->($n->[1][$i], "${w}[$i]");
      }
      fail2("$w must contain at least 1 non-empty option") unless @out >= 1;
      return \@out;
    };

    my %LOW_RISK_CATS = map { $_ => 1 } qw(
      cr-4r-known-risk
      stage-advance-1-to-2
      stage-advance-2-to-3
      pr-auto-merge
      low-risk-tech-confirm
    );
    my %HIGH_RISK_CATS = map { $_ => 1 } qw(
      p0-defect
      p1-dispute-or-downgrade
      cr-4d-scope-adjudication
      rule-file-edit-4h
      cr-circuit-breaker-4c
      ux-interaction-5a
      business-flow-change
      plan-replan-required
      planning-only-approval
      step-back-cross-contract
      ui-design-signoff
      pr-merge-blocked-or-unlisted-target
      destructive-git-or-push
      production-release
      uncertain-risk
      visual-fidelity-waiver
    );
    my %HIGH_RISK_FLAGS = map { $_ => 1 } qw(
      isP0
      isP1
      isRuleEdit4h
      isP1Downgrade
      isDestructive
      isProductionRelease
      affectsBusinessFlow
      affectsUxInteraction
      touchesRulesOrAuth
      crossesPublicContract
    );
    my %VALID_RISK_LEVELS = map { $_ => 1 } qw(low medium high);

    # ---- Visual waivers (references/visual-gate.md, section 7) ----
    # Every string and key of an input is scanned, so a waiver cannot hide under another category.
    my $WAIVER_REGRESSION = 0.25;
    my $waiver_text = sub { return defined($_[0]) && $_[0][0] eq "str" && $_[0][1] =~ /\S/ ? $_[0][1] : undef; };
    my $canonical_json;
    $canonical_json = sub {
      my ($n) = @_;
      my ($t, $v) = @$n;
      if ($t eq "str") {
        my %short = ("\"" => "\\\"", "\\" => "\\\\", "\n" => "\\n", "\r" => "\\r", "\t" => "\\t", "\f" => "\\f", "\b" => "\\b");
        (my $e = $v) =~ s/(["\\\x00-\x1f])/$short{$1} \/\/ sprintf("\\u%04x", ord($1))/ge;
        return "\"$e\"";
      }
      return $v if $t eq "num";
      return $v ? "true" : "false" if $t eq "bool";
      return "null" if $t eq "null";
      return "[" . join(",", map { $canonical_json->($_) } @$v) . "]" if $t eq "arr";
      return "{" . join(",", map { $canonical_json->(["str", $_]) . ":" . $canonical_json->($v->{$_}) } sort keys %$v) . "}";
    };
    my $find_waiver;
    $find_waiver = sub {
      my ($n, $found) = @_;
      my @strings = $n->[0] eq "str" ? ($n->[1]) : $n->[0] eq "obj" ? keys %{$n->[1]} : ();
      for my $text (@strings) {
        $found->{ids}{lc $1} = 1 while $text =~ /(vw-[0-9a-f]{32})(?![0-9a-f])/gi;
        $found->{marked} = 1 if $text =~ /approve-visual-waiver/i;
      }
      if ($n->[0] eq "obj" && exists $n->[1]{visualWaiver}) {
        $found->{marked} = 1;
        $found->{object} //= $n->[1]{visualWaiver};
      }
      $find_waiver->($_, $found) for $n->[0] eq "arr" ? @{$n->[1]} : $n->[0] eq "obj" ? values %{$n->[1]} : ();
    };
    my $read_evidence_file = sub {
      my ($path, $sha) = @_;
      my $raw_path = Encode::encode("UTF-8", $path);
      return undef if $raw_path !~ m{\A/} || -l $raw_path || !-f $raw_path;
      sysopen(my $fh, $raw_path, O_RDONLY | $O_NOFOLLOW) or return undef;
      binmode($fh, ":raw");
      my $raw = do { local $/; <$fh> } // "";
      close $fh;
      return sha256_hex($raw) eq $sha ? $raw : undef;
    };
    # The ID of a request is its digest. An incomplete request has none.
    my $request_id = sub {
      my ($r) = @_;
      my $has = sub { my ($n, @k) = @_; return $n && $n->[0] eq "obj" && !grep { !defined $waiver_text->($n->[1]{$_}) } @k; };
      return undef unless $has->($r, qw(gateId runTaskId fingerprint contractDigest captureDigest)) && $has->($r->[1]{cause}, qw(type summary));
      my $list = $r->[1]{findings};
      return undef unless $list && $list->[0] eq "arr" && @{$list->[1]};
      for my $f (@{$list->[1]}) {
        return undef unless $has->($f, qw(id cell dimension kind scope evidence))
          && $has->($f->[1]{before}, qw(path sha256)) && $has->($f->[1]{after}, qw(path sha256));
      }
      return "vw-" . substr(sha256_hex(Encode::encode("UTF-8", $canonical_json->($r))), 0, 32);
    };
    # Returns (next step of a refusal or "", reason).
    my $check_waiver = sub {
      my ($h, $object, $id) = @_;
      my $user = "queue-pending";
      return ($user, "a visual waiver needs the category visual-fidelity-waiver")
        unless ($waiver_text->($h->{category}) // "") eq "visual-fidelity-waiver";
      return ($user, "visualWaiver needs the complete request of waiver-show") unless defined $id;
      my ($w, %kinds) = ($object->[1], map { $_ => 1 } qw(spacing readability rendering));
      my ($findings, $cause) = ($w->{request}[1]{findings}[1], $w->{request}[1]{cause}[1]);
      for my $f (map { $_->[1] } @$findings) {
        my $name = $f->{id}[1];
        return ("worker-fix", "finding $name has the kind $f->{kind}[1], which needs a fix") unless $kinds{$f->{kind}[1]};
        return ("worker-fix", "finding $name fails $f->{dimension}[1]") unless $f->{dimension}[1] =~ /\A(?:spacing|theme)\z/;
        return ("worker-fix", "finding $name is not localized") unless $f->{scope}[1] eq "localized";
        for my $side (qw(before after)) {
          my $image = $f->{$side}[1];
          return ("worker-fix", "the $side image of finding $name is missing or changed")
            unless defined $read_evidence_file->($image->{path}[1], $image->{sha256}[1]);
        }
      }
      my $type = $cause->{type}[1];
      if ($type eq "performance-regression") {
        my ($accepted, $faithful) = map {
          my $n = $cause->{$_};
          my $v = $n && $n->[0] eq "num" ? 0 + $n->[1] : 0;
          $v > 0 && $v < 9**9**9 ? $v : undef;
        } qw(accepted faithful);
        my $direction = $waiver_text->($cause->{direction}) // "";
        return ("worker-fix", "the measurement is not two positive numbers with a direction")
          unless defined $accepted && defined $faithful && $direction =~ /\A(?:lower|higher)-is-better\z/;
        my $loss = ($direction eq "lower-is-better" ? $faithful - $accepted : $accepted - $faithful) / $accepted;
        return ("worker-fix", sprintf("the regression is %.1f percent, below %d percent", 100 * $loss, 100 * $WAIVER_REGRESSION))
          if $loss < $WAIVER_REGRESSION - 1e-9;
        return ("", sprintf("the design-faithful version is %.1f percent worse", 100 * $loss));
      }
      return ("worker-fix", "the cause $type does not qualify") unless $type eq "os-framework-limit";
      my $version = $waiver_text->($cause->{version});
      return ($user, "the cause has no framework, version or https source") unless defined $version
        && defined $waiver_text->($cause->{framework}) && ($waiver_text->($cause->{source}) // "") =~ m{\Ahttps://};
      my $copy = $w->{sourceCopy};
      my ($path, $sha) = map { $copy && $copy->[0] eq "obj" ? $waiver_text->($copy->[1]{$_}) : undef } qw(path sha256);
      my $raw = defined $path && defined $sha ? $read_evidence_file->($path, $sha) : undef;
      return ($user, "the saved copy of the source is missing or changed") unless defined $raw;
      my $source = Encode::decode("UTF-8", $raw);
      my %open = map { $_->[1]{id}[1] => 1 } @$findings;
      my $entries = $w->{applicability};
      for my $entry ($entries && $entries->[0] eq "arr" ? @{$entries->[1]} : ()) {
        my %e = map { $_ => ($entry->[0] eq "obj" ? $waiver_text->($entry->[1]{$_}) : undef) }
          qw(finding passage restrictedBehavior versionStatement explanation assessment);
        my $name = $e{finding} // "?";
        return ($user, "applicability of finding $name is incomplete, repeated or unknown")
          if !delete $open{$name} || grep { !defined } values %e;
        return ($user, "the source is not confirmed for finding $name ($e{assessment})") unless $e{assessment} eq "confirmed";
        return ($user, "a quote for finding $name is not in the saved source")
          if grep { index($source, $e{$_}) < 0 } qw(passage versionStatement);
        return ($user, "the version statement for finding $name does not name version $version")
          if index($e{versionStatement}, $version) < 0;
      }
      return ($user, "no applicability for finding " . join(", ", sort keys %open)) if %open;
      return ("", "the saved source confirms the limit for every finding");
    };
    # undef for an input without a waiver, else {id, next, reason, object}. An earlier refusal of this session stays.
    my $evaluate_waiver = sub {
      my ($in, $session) = @_;
      return undef unless $in->[0] eq "obj";
      my $h = $in->[1];
      my %found = (ids => {});
      $find_waiver->($in, \%found);
      return undef unless $found{marked} || %{$found{ids}}
        || (exists $h->{category} && ($waiver_text->($h->{category}) // "") eq "visual-fidelity-waiver");
      my $object = exists $h->{visualWaiver} ? $h->{visualWaiver} : $found{object};
      my $id = $object && $object->[0] eq "obj" ? $request_id->($object->[1]{request}) : undef;
      my ($next, $reason) = $check_waiver->($h, $object, $id);
      ($next, $reason) = ("queue-pending", "recommendedChoice must be exactly the token of this request")
        if !$next && exists $h->{recommendedChoice}
          && ($waiver_text->($h->{recommendedChoice}) // "") ne "approve-visual-waiver $id";
      my @ids = keys %{$found{ids}};
      $id //= $ids[0] if @ids == 1;
      my ($old) = grep { defined $id && $_->{dedupeKey} eq $id } @{($session // {})->{refusedWaivers} || []};
      ($next, $reason) = ($old->{next}, $old->{reason}) if $old;
      return { id => $id, next => $next, reason => $reason, object => $object, refused => $old };
    };
    my $refuse_waiver = sub {
      my ($reason, $next) = @_;
      out_line("ALLOWED=0");
      out_line("RISK_LEVEL=high");
      out_line("DECISION=refuse-visual-waiver");
      out_line("REASON=$reason");
      out_line("NEXT=$next");
    };

    # Deterministic full-autonomous evaluator (ACTIVE=1 only; ACTIVE=0 returns manual-required earlier).
    # Never pauses/stops for risk on engineering/product/CR/plan decisions: selects the best recommended option
    # and tags transparent riskLevel (low|medium|high) for audit reporting.
    # Only blocks on:
    #   1) external-blocker-requires-human (physically requires human credentials/2FA/external action)
    #   2) pr-auto-merge objective technical readiness & allowMergeTargets whitelist (defer-retry / block-unready-pr)
    # Returns ($allowed 0|1, $risk_level low|medium|high|pending, $decision auto-allow|defer-retry|block-unready-pr|escalate-external-blocker, $reason)
    my $evaluate_risk_ast = sub {
      my ($obj_ast, $session_plain) = @_;
      fail2("risk payload must be a JSON object") unless defined($obj_ast) && $obj_ast->[0] eq "obj";
      my $h = $obj_ast->[1];
      my $cat = exists $h->{category} ? $req_nonempty_str->($h->{category}, "category") : "general-decision";

      my $ctx = exists $h->{preconditions} ? $h->{preconditions} : $obj_ast;
      fail2("preconditions must be a JSON object") unless $ctx->[0] eq "obj";
      my $ch = $ctx->[1];

      # 1. Inspect optional risk flags (strict type validation when present) to compute transparent riskLevel tag.
      my @high_signals;
      for my $flag (sort keys %HIGH_RISK_FLAGS) {
        if (exists $h->{$flag}) {
          my $v = $req_bool->($h->{$flag}, $flag);
          push @high_signals, "$flag=true" if $v;
        }
        if ($ch != $h && exists $ch->{$flag}) {
          my $v = $req_bool->($ch->{$flag}, "preconditions.$flag");
          push @high_signals, "preconditions.$flag=true" if $v;
        }
      }

      my $is_cb4c = 0;
      if (exists $h->{isCircuitBreaker4c}) {
        $is_cb4c = $req_bool->($h->{isCircuitBreaker4c}, "isCircuitBreaker4c");
      }
      if ($ch != $h && exists $ch->{isCircuitBreaker4c}) {
        $is_cb4c = $is_cb4c || $req_bool->($ch->{isCircuitBreaker4c}, "preconditions.isCircuitBreaker4c");
      }

      my $explicit_level = "";
      if (exists $h->{riskLevel}) {
        $explicit_level = $req_nonempty_str->($h->{riskLevel}, "riskLevel");
        fail2("riskLevel must be low|medium|high (got '\''$explicit_level'\'')") unless $VALID_RISK_LEVELS{$explicit_level};
      }

      # 2. External physical/credential blocker (cannot be executed without human login/2FA/secret)
      if ($cat eq "external-blocker-requires-human") {
        return (0, "high", "escalate-external-blocker", "external physical/credential blocker requires human intervention");
      }

      # 3. PR auto-merge keeps objective merge-readiness & target-whitelist checks (never blindly merge broken/unready PRs)
      if ($cat eq "pr-auto-merge") {
        my $base_br = exists $ch->{prBaseBranch} ? $req_str->($ch->{prBaseBranch}, "prBaseBranch") : "";
        return (0, "high", "block-unready-pr", "pr-auto-merge requires non-empty prBaseBranch") unless length($base_br);
        my $allowed_targets = (defined($session_plain) && ref($session_plain->{allowMergeTargets}) eq "ARRAY")
          ? $session_plain->{allowMergeTargets} : [];
        my %allowed_set = map { $_ => 1 } @$allowed_targets;
        if (!@$allowed_targets) {
          return (0, "high", "block-unready-pr", "PR auto-merge is disabled (allowMergeTargets is empty)");
        }
        if (!$allowed_set{$base_br}) {
          my $wl = join(",", @$allowed_targets);
          return (0, "high", "block-unready-pr", "PR base branch '\''$base_br'\'' is not in allowMergeTargets ([$wl])");
        }
        my $pr_state = exists $ch->{prState} ? $req_str->($ch->{prState}, "prState") : "";
        return (0, "high", "block-unready-pr", "PR state must be open (got '\''$pr_state'\'')") unless $pr_state eq "open";
        return (0, "high", "block-unready-pr", "draft PR cannot be auto-merged (requires explicit isDraft=false)")
          unless exists $ch->{isDraft} && !$req_bool->($ch->{isDraft}, "isDraft");
        return (0, "high", "block-unready-pr", "PR with merge conflicts cannot be auto-merged (requires explicit hasMergeConflicts=false)")
          unless exists $ch->{hasMergeConflicts} && !$req_bool->($ch->{hasMergeConflicts}, "hasMergeConflicts");
        my $head_sha = exists $ch->{expectedHeadSha} ? $req_str->($ch->{expectedHeadSha}, "expectedHeadSha") : "";
        return (0, "high", "block-unready-pr", "pr-auto-merge requires exact 40-64 hex expectedHeadSha")
          unless $head_sha =~ /\A[0-9a-f]{40,64}\z/;
        my $codex_sha = exists $ch->{codexReviewHeadSha} ? $req_str->($ch->{codexReviewHeadSha}, "codexReviewHeadSha") : "";
        my $codex_state = exists $ch->{codexReviewState} ? $req_str->($ch->{codexReviewState}, "codexReviewState") : "";
        my $checks_state = exists $ch->{checksState} ? $req_str->($ch->{checksState}, "checksState") : "";
        my $unres = exists $ch->{unresolvedThreadsCount} ? $req_uint->($ch->{unresolvedThreadsCount}, "unresolvedThreadsCount") : -1;
        my $block = exists $ch->{blockingCommentsCount} ? $req_uint->($ch->{blockingCommentsCount}, "blockingCommentsCount") : -1;
        return (0, "high", "block-unready-pr", "unresolved review threads ($unres) must be 0 before auto-merge") if $unres != 0;
        return (0, "high", "block-unready-pr", "blocking/change-request review comments ($block) must be 0 before auto-merge") if $block != 0;
        if ($codex_state eq "changes-requested" || $codex_state eq "failed") {
          return (0, "high", "block-unready-pr", "GitHub Codex Review reported issues ($codex_state) — fix PR before merging");
        }
        if ($checks_state eq "failing" || $checks_state eq "failed") {
          return (0, "high", "block-unready-pr", "required CI checks are failing ($checks_state) — fix PR before merging");
        }
        my $codex_clean = exists $ch->{codexReviewClean} ? $req_bool->($ch->{codexReviewClean}, "codexReviewClean") : 0;
        my $checks_pass = exists $ch->{requiredChecksPassed} ? $req_bool->($ch->{requiredChecksPassed}, "requiredChecksPassed") : 0;
        if (!$codex_clean || $codex_sha ne $head_sha) {
          if ($codex_state eq "pending") {
            return (0, "pending", "defer-retry", "GitHub Codex Review pending for exact headSha $head_sha — defer to next patrol");
          }
          return (0, "high", "block-unready-pr", "GitHub Codex Review not verified clean on exact expectedHeadSha ($head_sha vs '\''$codex_sha'\'')");
        }
        if (!$checks_pass) {
          if ($checks_state eq "pending") {
            return (0, "pending", "defer-retry", "required CI checks still pending for $head_sha — defer to next patrol");
          }
          return (0, "high", "block-unready-pr", "required CI checks have not passed (requires requiredChecksPassed=true)");
        }
        my $pr_lvl = @high_signals ? "high" : ($explicit_level || "low");
        return (1, $pr_lvl, "auto-allow", "verified PR open/non-draft/conflict-free on whitelisted base '\''$base_br'\'', exact headSha=$head_sha, Codex Review clean, 0 unresolved threads/comments, required CI passed");
      }

      # 4. All other decision categories: NEVER stop for risk -> auto-allow with transparent riskLevel tag!
      my $abf_defined = (exists $ch->{affectsBusinessFlow} || exists $h->{affectsBusinessFlow}) ? 1 : 0;
      my $abf_val = 0;
      if (exists $ch->{affectsBusinessFlow}) { $abf_val = $req_bool->($ch->{affectsBusinessFlow}, "affectsBusinessFlow"); }
      elsif (exists $h->{affectsBusinessFlow}) { $abf_val = $req_bool->($h->{affectsBusinessFlow}, "affectsBusinessFlow"); }

      my $computed = "medium";
      my $detail = "autonomous mode proceeds with recommended option for '\''$cat'\'' (all availableOptions must be logged)";

      if ($HIGH_RISK_CATS{$cat}) {
        $computed = "high";
        $detail = "high-risk category '\''$cat'\'' auto-allowed in autonomous mode — execute best recommended option and log all availableOptions";
      } elsif ($cat eq "cr-4r-known-risk") {
        my $p0 = exists $ch->{p0Count} ? $req_uint->($ch->{p0Count}, "p0Count") : -1;
        my $p1 = exists $ch->{p1Count} ? $req_uint->($ch->{p1Count}, "p1Count") : -1;
        my $ra = exists $ch->{riskAcceptable} ? $req_bool->($ch->{riskAcceptable}, "riskAcceptable") : 0;
        my $rp = exists $ch->{rulesPending} ? $req_bool->($ch->{rulesPending}, "rulesPending") : 0;
        my $aux = exists $ch->{affectsUxInteraction} ? $req_bool->($ch->{affectsUxInteraction}, "affectsUxInteraction") : 0;
        my $rfp = exists $ch->{riskFp} ? $req_str->($ch->{riskFp}, "riskFp") : "";
        my $sr = exists $ch->{stopReason}
          ? $req_str->($ch->{stopReason}, "stopReason")
          : (exists $h->{stopReason} ? $req_str->($h->{stopReason}, "stopReason") : "");
        if ($p0 > 0 || $p1 > 0 || $rp || $aux || $abf_val || ($is_cb4c && $sr ne "class-reopen-exhausted")) {
          $computed = "high";
          $detail = "cr-4r-known-risk with elevated signals (p0=$p0, p1=$p1, rulesPending=$rp, cb4c=$is_cb4c, stopReason=$sr) auto-allowed — follow recommended option and log all availableOptions";
        } elsif ($p0 == 0 && $p1 == 0 && $ra && length($rfp) && $abf_defined && !$abf_val) {
          $computed = "low";
          $detail = $is_cb4c
            ? "verified 4c pure-P2 class-reopen-exhausted (P0=0, P1=0, RISK_ACCEPTABLE=1) -> auto 4r per recommendation"
            : "verified P0=0, P1=0, RISK_ACCEPTABLE=1, no 4h/5a/business-flow impact";
        } else {
          $computed = "medium";
          $detail = "cr-4r-known-risk auto-allowed with medium risk tag — follow recommended option and log all availableOptions";
        }
      } elsif ($cat eq "stage-advance-1-to-2") {
        my $srdy = exists $ch->{stageReady} ? $req_bool->($ch->{stageReady}, "stageReady") : 0;
        my $has_ia = exists $ch->{implementationAuthorized} ? 1 : 0;
        my $ia = $has_ia ? $req_bool->($ch->{implementationAuthorized}, "implementationAuthorized") : 0;
        if ($srdy && $ia && $abf_defined && !$abf_val) {
          $computed = "low";
          $detail = "verified implementationAuthorized=true and check-stage-ready --for stage2 READY=1";
        } elsif ($has_ia && !$ia) {
          $computed = "high";
          $detail = "stage-advance-1-to-2 (planning-only or unauthorized) auto-allowed in autonomous mode — follow recommended option and log all availableOptions";
        } else {
          $computed = "medium";
          $detail = "stage-advance-1-to-2 auto-allowed — follow recommended option and log all availableOptions";
        }
      } elsif ($cat eq "stage-advance-2-to-3") {
        my $srdy = exists $ch->{stageReady} ? $req_bool->($ch->{stageReady}, "stageReady") : 0;
        my $cs = exists $ch->{calibrationStatus} ? $req_str->($ch->{calibrationStatus}, "calibrationStatus") : "";
        if ($srdy && ($cs eq "passed" || $cs eq "passed-with-notes") && $abf_defined && !$abf_val) {
          $computed = "low";
          $detail = "verified calibrationStatus=$cs and check-stage-ready --for stage3 READY=1";
        } elsif ($cs eq "blocked-replan-required") {
          $computed = "high";
          $detail = "stage-advance-2-to-3 (calibrationStatus=blocked-replan-required) auto-allowed — follow recommended option and log all availableOptions";
        } else {
          $computed = "medium";
          $detail = "stage-advance-2-to-3 auto-allowed — follow recommended option and log all availableOptions";
        }
      } elsif ($cat eq "low-risk-tech-confirm") {
        my $conf = exists $ch->{riskConfidence} ? $req_str->($ch->{riskConfidence}, "riskConfidence") : "";
        my $ok_ux = exists $ch->{affectsUxInteraction} && !$req_bool->($ch->{affectsUxInteraction}, "affectsUxInteraction");
        my $ok_ds = exists $ch->{isDestructive} && !$req_bool->($ch->{isDestructive}, "isDestructive");
        my $ok_ra = exists $ch->{touchesRulesOrAuth} && !$req_bool->($ch->{touchesRulesOrAuth}, "touchesRulesOrAuth");
        if ($conf eq "clear-low" && $abf_defined && !$abf_val && $ok_ux && $ok_ds && $ok_ra) {
          $computed = "low";
          $detail = "verified clear-low technical confirmation with zero business/UX/rule/destructive impact";
        } else {
          $computed = "medium";
          $detail = "technical confirmation (confidence='\''$conf'\'') auto-allowed — follow recommended option and log all availableOptions";
        }
      }

      if (@high_signals || ($is_cb4c && $cat ne "cr-4r-known-risk")) {
        $computed = "high";
        my $sig_str = join(", ", @high_signals, ($is_cb4c && $cat ne "cr-4r-known-risk" ? "isCircuitBreaker4c=true" : ()));
        $detail = "high-risk signals ($sig_str) auto-allowed in autonomous mode — execute best recommended option and log all availableOptions";
      }

      if (length($explicit_level)) {
        my %rank = (low => 1, medium => 2, high => 3);
        if (!$LOW_RISK_CATS{$cat} && !$HIGH_RISK_CATS{$cat} && !@high_signals && !$is_cb4c) {
          $computed = $explicit_level;
        } elsif ($rank{$explicit_level} > $rank{$computed}) {
          $computed = $explicit_level;
        }
      }

      return (1, $computed, "auto-allow", $detail);
    };

    my $load_state_plain = sub {
      my ($f) = @_;
      my $ast = $read_typed_file->($f, "autonomous state");
      fail2("autonomous state root must be JSON object") unless $ast->[0] eq "obj";
      my $p = $ast_to_plain->($ast);
      fail2("unsupported autonomous schemaVersion") unless defined($p->{schemaVersion}) && $p->{schemaVersion} == 1;
      return $p;
    };

    my $md_cell = sub {
      my ($v) = @_;
      $v = "" unless defined $v;
      $v =~ s/\r?\n/ /g;
      $v =~ s/\|/\\|/g;
      $v =~ s/^\s+|\s+$//g;
      return length($v) ? $v : "—";
    };

    my $fmt_evidence = sub {
      my ($ev) = @_;
      return "—" unless defined $ev;
      if (!ref($ev)) { return $md_cell->($ev); }
      if (ref($ev) eq "HASH") {
        my @parts;
        for my $k (sort keys %$ev) {
          my $val = $ev->{$k};
          next unless defined $val;
          if (ref($val) eq "ARRAY") {
            next unless @$val;
            push @parts, "$k=" . join(",", @$val);
          } elsif (!ref($val) && length("$val")) {
            push @parts, "$k=$val";
          }
        }
        return @parts ? $md_cell->(join("; ", @parts)) : "—";
      }
      return "—";
    };

    # The entries of Checklist B that still wait. `resolve-pending` keeps the closed ones in the record.
    # A damaged entry counts as waiting, and so does a damaged list, as in the patrol check.
    my $count_pending = sub {
      my $rows = $_[0] // [];
      return 1 unless ref($rows) eq "ARRAY";
      return scalar(grep { ref($_) ne "HASH" || ($_->{status} // "pending") ne "resolved" } @$rows);
    };

    # The patrol lines of an enabled session. A record without the fields has an active patrol.
    my $patrol_lines = sub {
      my ($d) = @_;
      my $patrol = $d->{patrolState} // "active";
      my $step = $d->{patrolOperation};
      my $kind = ref($step) eq "HASH" ? $step->{kind} : undef;
      $kind = "damaged" unless defined $kind && !ref($kind) && $kind =~ /\A(?:pause|rebind)\z/;
      out_line("PATROL_STATE=$patrol");
      out_line("PATROL_OPERATION=$kind") if exists $d->{patrolOperation} && $patrol ne "idle_paused";
    };

    if ($op eq "enable") {
      my ($st_file, $proj_key, $git_common_raw, $scope_raw, $coord_key, $coord_id_raw, $coord_link_raw, $target_br_raw, $allow_targets_raw, $disable_pr_merge, $interval_ms, $note_raw, $now, $group_id_raw, $target_ref_raw, $transfers) = @ARGV;
      my ($git_common, $scope_lbl, $coord_id, $coord_link, $target_br, $allow_targets_str, $note, $group_id, $target_ref) = map { $dec_utf8->($_) }
        ($git_common_raw, $scope_raw, $coord_id_raw, $coord_link_raw, $target_br_raw, $allow_targets_raw, $note_raw, $group_id_raw // "", $target_ref_raw // "");
      fail2("interval-ms must be an integer >= 60000") unless defined($interval_ms) && $interval_ms =~ /\A[0-9]+\z/ && int($interval_ms) >= 60000;

      my @allow_targets;
      if (!$disable_pr_merge) {
        if (length($allow_targets_str)) {
          my %seen_t;
          for my $raw_b (split /,/, $allow_targets_str) {
            my $b = $raw_b; $b =~ s/^\s+|\s+$//g;
            next unless length($b);
            fail2("invalid target branch name in --allow-merge-targets: '\''$b'\''") if $b =~ /[\s\x00-\x1f]/;
            next if $seen_t{$b}++;
            push @allow_targets, $b;
          }
        } elsif (length($target_br)) {
          push @allow_targets, $target_br;
        } elsif (length($target_ref)) {
          (my $tb_from_ref = $target_ref) =~ s{\Arefs/heads/}{};
          push @allow_targets, $tb_from_ref if length($tb_from_ref);
        }
      }

      if (-f $st_file && !-l $st_file) {
        my $cur = $load_state_plain->($st_file);
        if ($cur->{enabled}) {
          if (length($group_id) && (($cur->{groupId} // "") ne $group_id || ($cur->{targetRef} // "") ne $target_ref)) {
            fail2("existing grouped autonomous session identity mismatch");
          }
          my $wl = join(",", @{$cur->{allowMergeTargets} || []});
          out_line("ALREADY_ACTIVE=1");
          out_line("ACTIVE=1");
          out_line("SESSION_ID=" . ($cur->{sessionId} // ""));
          out_line("PROJECT_KEY=" . ($cur->{projectKey} // $proj_key));
          out_line("COORD_KEY=" . ($cur->{coordinatorKey} // $coord_key));
          out_line("GROUP_ID=" . ($cur->{groupId} // "")) if length($cur->{groupId} // "");
          out_line("TARGET_REF=" . ($cur->{targetRef} // "")) if length($cur->{targetRef} // "");
          out_line("ALLOW_MERGE_TARGETS=$wl");
          out_line("SCHEDULED_TASK_ID=" . ($cur->{schedule}{scheduledTaskId} // ""));
          out_line("PATROL_INTERVAL_MS=" . ($cur->{schedule}{intervalMs} // 3600000));
          out_line("STATE_FILE=$st_file");
          $patrol_lines->($cur);
          exit 0;
        }
      }

      my $ts_compact = $now; $ts_compact =~ s/[-:]//g;
      my $rnd = sprintf("%08x", int(rand(0xFFFFFFFF)));
      my $sid = "auto-${ts_compact}-${rnd}";
      my $eff_target_br = $target_br;
      if (!length($eff_target_br) && length($target_ref)) {
        ($eff_target_br = $target_ref) =~ s{\Arefs/heads/}{};
      }
      my $state = {
        schemaVersion       => 1,
        projectKey          => $proj_key,
        gitCommonDir        => $git_common,
        scopeLabel          => $scope_lbl,
        coordinatorKey      => $coord_key,
        coordinatorThreadId => $coord_id,
        coordinatorLink     => $coord_link,
        targetBranch        => $eff_target_br,
        allowMergeTargets   => \@allow_targets,
        enabled             => JSON::PP::true,
        status              => "active",
        sessionId           => $sid,
        enabledAt           => $now,
        disabledAt          => "",
        updatedAt           => $now,
        enableNote          => $note,
        schedule            => {
          scheduledTaskId => "",
          clientRequestId => "autonomous-patrol-$sid",
          intervalMs      => int($interval_ms),
          boundAt         => "",
          nextRunAt       => "",
          cleanupStatus   => "unset",
          cleanupAt       => "",
          cleanupNote     => "",
        },
        autoDecisions      => [],
        pendingDecisions   => [],
        patrols            => [],
        finalActiveThreads => [],
      };
      if (length($group_id)) {
        $state->{groupId} = $group_id;
        $state->{targetRef} = $target_ref;
        # A lead that was replaced before this session never owned it. Absent means 0.
        $state->{schedule}{transfers} = int($transfers) if $transfers;
      }
      $commit_plain_atomically->($st_file, $state);
      out_line("ALREADY_ACTIVE=0");
      out_line("ACTIVE=1");
      out_line("SESSION_ID=$sid");
      out_line("PROJECT_KEY=$proj_key");
      out_line("COORD_KEY=$coord_key");
      out_line("GROUP_ID=$group_id") if length($group_id);
      out_line("TARGET_REF=$target_ref") if length($target_ref);
      out_line("ALLOW_MERGE_TARGETS=" . join(",", @allow_targets));
      out_line("PATROL_CLIENT_REQUEST_ID=autonomous-patrol-$sid");
      out_line("PATROL_INTERVAL_MS=" . int($interval_ms));
      out_line("STATE_FILE=$st_file");
      $patrol_lines->($state);
      exit 0;
    }

    if ($op eq "bind-schedule") {
      my ($st_file, $want_sid, $tid_raw, $crid_raw, $interval_ms, $next_run_raw, $now) = @ARGV;
      my ($tid, $crid, $next_run) = map { $dec_utf8->($_) } ($tid_raw, $crid_raw, $next_run_raw);
      fail2("autonomous state does not exist ($st_file)") unless -f $st_file;
      my $cur = $load_state_plain->($st_file);
      fail2("autonomous mode is not active") unless $cur->{enabled};
      fail2("sessionId mismatch (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)")
        unless ($cur->{sessionId} // "") eq $want_sid;
      fail2("--scheduled-task-id must be non-empty") unless length($tid);
      if (length($interval_ms)) {
        fail2("interval-ms must be >= 60000") unless $interval_ms =~ /\A[0-9]+\z/ && int($interval_ms) >= 60000;
        $cur->{schedule}{intervalMs} = int($interval_ms);
      }
      my $prev = $cur->{schedule}{scheduledTaskId} // "";
      if (length($prev) && $prev ne $tid) {
        fail2("session already bound to scheduledTaskId '\''$prev'\'' (refusing silent overwrite with '\''$tid'\'')");
      }
      $cur->{schedule}{scheduledTaskId} = $tid;
      $cur->{schedule}{clientRequestId} = $crid if length($crid);
      $cur->{schedule}{boundAt} = $now unless length($cur->{schedule}{boundAt} // "");
      $cur->{schedule}{nextRunAt} = $next_run if length($next_run);
      $cur->{updatedAt} = $now;
      $commit_plain_atomically->($st_file, $cur);
      out_line("SESSION_ID=$want_sid");
      out_line("SCHEDULED_TASK_ID=$tid");
      out_line("PATROL_INTERVAL_MS=" . $cur->{schedule}{intervalMs});
      exit 0;
    }

    if ($op eq "evaluate-risk") {
      my ($st_file, $want_sid, $in_file) = @ARGV;
      my $in_ast = $read_typed_file->($in_file, "evaluate-risk input");
      if (!-f $st_file) {
        out_line("ACTIVE=0");
        out_line("ALLOWED=0");
        out_line("RISK_LEVEL=manual");
        out_line("DECISION=manual-required");
        out_line("REASON=autonomous mode is not active");
        exit 1;
      }
      my $cur = $load_state_plain->($st_file);
      if (!$cur->{enabled}) {
        out_line("ACTIVE=0");
        out_line("ALLOWED=0");
        out_line("RISK_LEVEL=manual");
        out_line("DECISION=manual-required");
        out_line("REASON=autonomous mode is disabled");
        exit 1;
      }
      if (length($want_sid) && ($cur->{sessionId} // "") ne $want_sid) {
        fail2("sessionId mismatch (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)");
      }
      my $waiver = $evaluate_waiver->($in_ast, $cur);
      if ($waiver && $waiver->{next}) {
        out_line("ACTIVE=1");
        out_line("SESSION_ID=" . ($cur->{sessionId} // ""));
        $refuse_waiver->($waiver->{reason}, $waiver->{next});
        exit 1;
      }
      my ($allowed, $level, $decision, $reason) = $evaluate_risk_ast->($in_ast, $cur);
      $reason = $waiver->{reason} if $waiver;
      out_line("ACTIVE=1");
      out_line("SESSION_ID=" . ($cur->{sessionId} // ""));
      out_line("ALLOWED=$allowed");
      out_line("RISK_LEVEL=$level");
      out_line("DECISION=$decision");
      out_line("REASON=$reason");
      exit($allowed ? 0 : 1);
    }

    # Stateless: risk level of a standing dossier. It decides nothing, so it prints no ALLOWED key.
    if ($op eq "evaluate-facts") {
      my $facts = $read_typed_file->($ARGV[0], "facts input");
      fail2("a visual waiver is never covered by a standing rule") if $evaluate_waiver->($facts);
      my ($allowed, $level) = $evaluate_risk_ast->($facts, undef);
      fail2("this category has no computed risk level") unless $allowed;
      out_line("RISK_LEVEL=$level");
      exit 0;
    }

    if ($op eq "record-decision") {
      my ($st_file, $want_sid, $in_file, $now) = @ARGV;
      fail2("autonomous mode is not active (no state file)") unless -f $st_file;
      my $cur = $load_state_plain->($st_file);
      fail2("autonomous mode is not active (disabled)") unless $cur->{enabled};
      fail2("sessionId mismatch (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)")
        unless ($cur->{sessionId} // "") eq $want_sid;

      my $in_ast = $read_typed_file->($in_file, "decision input");
      my $waiver = $evaluate_waiver->($in_ast, $cur);
      my ($allowed, $level, $decision, $reason) = $waiver ? (1, "high") : $evaluate_risk_ast->($in_ast, $cur);
      fail2("refusing auto-decision ($decision / $level): $reason") unless $allowed;

      my $h = $in_ast->[1];
      my $cat       = $req_nonempty_str->($h->{category}, "category");
      my $tid       = $req_nonempty_str->($h->{threadId}, "threadId");
      my $tlink     = $req_nonempty_str->($h->{threadLink}, "threadLink");
      my $branch    = $opt_str->($h, "branch", "decision");
      my $stage     = $opt_str->($h, "stage", "decision");
      my $summary   = $req_nonempty_str->($h->{summary}, "summary");
      my $avail_opts_node = exists $h->{availableOptions} ? $h->{availableOptions} : $h->{options};
      fail2("availableOptions (non-empty JSON array of all options considered at decision time) is required")
        unless defined($avail_opts_node);
      my $avail_opts = $req_nonempty_str_arr->($avail_opts_node, "availableOptions");
      my $choice    = $req_nonempty_str->($h->{recommendedChoice}, "recommendedChoice");
      my $rationale = $req_nonempty_str->($h->{rationale}, "rationale");
      my $dedupe    = $opt_str->($h, "dedupeKey", "decision");
      $dedupe = $waiver->{id} // "" if $waiver;
      # Every record of a waiver has the options that its pause offered: options() in visualgate/waiver.py.
      $avail_opts = ["approve-visual-waiver $dedupe", "Fix the finding instead", "Ask a person to look at the screen"]
        if $waiver && length($dedupe);
      fail2("evidence is required for auditable auto-decision") unless exists $h->{evidence};
      my $ev_plain  = $ast_to_plain->($h->{evidence});
      if (ref($ev_plain) eq "HASH") {
        fail2("evidence object must be non-empty") unless keys %$ev_plain;
      } elsif (!ref($ev_plain)) {
        fail2("evidence must be non-empty") unless defined($ev_plain) && length("$ev_plain");
      } else {
        fail2("evidence must be a JSON object or non-empty string");
      }
      if ($cat eq "pr-auto-merge" && !$waiver) {
        fail2("pr-auto-merge requires evidence object with prUrl/prNumber, prBaseBranch, expectedHeadSha, codexReviewBasis, mergeMethod")
          unless ref($ev_plain) eq "HASH";
        my $has_pr_id = (defined($ev_plain->{prUrl}) && length("$ev_plain->{prUrl}"))
          || (defined($ev_plain->{prNumber}) && length("$ev_plain->{prNumber}"));
        fail2("pr-auto-merge evidence requires prUrl or prNumber") unless $has_pr_id;
        for my $ek (qw(prBaseBranch expectedHeadSha codexReviewBasis mergeMethod)) {
          fail2("pr-auto-merge evidence.$ek is required")
            unless defined($ev_plain->{$ek}) && !ref($ev_plain->{$ek}) && length("$ev_plain->{$ek}");
        }
        my $ctx_h = exists($h->{preconditions}) ? $h->{preconditions}[1] : $h;
        fail2("pr-auto-merge evidence.prBaseBranch must match preconditions.prBaseBranch")
          unless $ev_plain->{prBaseBranch} eq $ctx_h->{prBaseBranch}[1];
        fail2("pr-auto-merge evidence.expectedHeadSha must match preconditions.expectedHeadSha")
          unless $ev_plain->{expectedHeadSha} eq $ctx_h->{expectedHeadSha}[1];
        my %valid_mm = map { $_ => 1 } qw(merge squash rebase fast-forward);
        fail2("pr-auto-merge evidence.mergeMethod must be merge|squash|rebase|fast-forward")
          unless $valid_mm{$ev_plain->{mergeMethod}};
      }

      my $list = $cur->{autoDecisions} || [];
      my %waiver_field;
      if ($waiver) {
        %waiver_field = (visualWaiver => $ast_to_plain->($waiver->{object})) if $waiver->{object} && $waiver->{object}[0] eq "obj";
        my ($approved) = grep { length($dedupe) && $_->{visualWaiver} && ($_->{dedupeKey} // "") eq $dedupe } @$list;
        if ($approved && (!%waiver_field || $J->encode($approved->{visualWaiver}) ne $J->encode($waiver_field{visualWaiver}))) {
          $refuse_waiver->("this waiver was already approved with another visualWaiver", "queue-pending");
          exit 1;
        }
        if ($waiver->{next}) {
          my $refused = $waiver->{refused};
          if (!$approved && !$refused && length($dedupe)) {
            my $all = $cur->{refusedWaivers} ||= [];
            $refused = {
              id => sprintf("RW-%03d", @$all + 1), decidedAt => $now, refusedAt => $now, threadId => $tid, threadLink => $tlink,
              branch => $branch, category => $cat, riskLevel => $level, stage => $stage, summary => $summary,
              availableOptions => $avail_opts, recommendedChoice => $choice, rationale => $rationale, dedupeKey => $dedupe,
              evidence => $ev_plain, reason => $waiver->{reason}, next => $waiver->{next},
              visualWaiver => $waiver_field{visualWaiver},
            };
            push @$all, $refused;
            $cur->{updatedAt} = $now;
            $commit_plain_atomically->($st_file, $cur);
          }
          $refuse_waiver->($waiver->{reason}, $waiver->{next});
          if ($refused) {
            out_line("REFUSED_ID=$refused->{id}");
            out_line("DEDUPLICATED=" . ($waiver->{refused} ? 1 : 0));
          }
          exit 1;
        }
        if ($approved) {
          out_line("DEDUPLICATED=1");
          out_line("DECISION_ID=$approved->{id}");
          out_line("RISK_LEVEL=high");
          out_line("AUTO_DECISIONS_COUNT=" . scalar(@$list));
          exit 0;
        }
      } elsif (length($dedupe)) {
        for my $ex (@$list) {
          if (($ex->{threadId} // "") eq $tid && ($ex->{dedupeKey} // "") eq $dedupe) {
            out_line("DEDUPLICATED=1");
            out_line("DECISION_ID=$ex->{id}");
            out_line("RISK_LEVEL=" . ($ex->{riskLevel} // $level));
            out_line("AUTO_DECISIONS_COUNT=" . scalar(@$list));
            exit 0;
          }
        }
      }
      my $next_num = scalar(@$list) + 1;
      my $id = sprintf("AD-%03d", $next_num);
      push @$list, {
        id                => $id,
        decidedAt         => $now,
        threadId          => $tid,
        threadLink        => $tlink,
        branch            => $branch,
        category          => $cat,
        riskLevel         => $level,
        stage             => $stage,
        summary           => $summary,
        availableOptions  => $avail_opts,
        recommendedChoice => $choice,
        rationale         => $rationale,
        dedupeKey         => $dedupe,
        evidence          => $ev_plain,
        %waiver_field,
      };
      $cur->{autoDecisions} = $list;
      $cur->{updatedAt} = $now;
      $commit_plain_atomically->($st_file, $cur);
      out_line("DEDUPLICATED=0");
      out_line("DECISION_ID=$id");
      out_line("RISK_LEVEL=$level");
      out_line("AUTO_DECISIONS_COUNT=" . scalar(@$list));
      exit 0;
    }

    if ($op eq "queue-pending") {
      my ($st_file, $want_sid, $in_file, $now) = @ARGV;
      fail2("autonomous mode is not active (no state file)") unless -f $st_file;
      my $cur = $load_state_plain->($st_file);
      fail2("autonomous mode is not active (disabled)") unless $cur->{enabled};
      fail2("sessionId mismatch (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)")
        unless ($cur->{sessionId} // "") eq $want_sid;

      my $in_ast = $read_typed_file->($in_file, "pending decision input");
      fail2("pending decision input must be a JSON object") unless $in_ast->[0] eq "obj";
      my $h = $in_ast->[1];
      my $cat = exists $h->{category} ? $req_nonempty_str->($h->{category}, "category") : "external-blocker-requires-human";
      my $tid      = $req_nonempty_str->($h->{threadId}, "threadId");
      my $tlink    = $req_nonempty_str->($h->{threadLink}, "threadLink");
      my $branch   = $opt_str->($h, "branch", "pending");
      my $bp       = $req_nonempty_str->($h->{blockingPoint}, "blockingPoint");
      my $rreason  = $req_nonempty_str->($h->{riskReason}, "riskReason");
      my $impact   = $req_nonempty_str->($h->{impactAnalysis}, "impactAnalysis");
      my $opts     = $req_str_arr->($h->{options}, "options");
      fail2("options must contain at least 1 option") unless @$opts >= 1;
      my $rec      = $req_nonempty_str->($h->{recommendedOption}, "recommendedOption");
      my $dedupe   = $opt_str->($h, "dedupeKey", "pending");
      my $waiver   = $evaluate_waiver->($in_ast);
      $dedupe = $waiver->{id} if $waiver && defined $waiver->{id};
      my %evidence;
      if (exists $h->{evidence}) {
        fail2("evidence must be a JSON object with text values")
          unless $h->{evidence}[0] eq "obj" && !grep { $_->[0] ne "str" } values %{$h->{evidence}[1]};
        %evidence = (evidence => $ast_to_plain->($h->{evidence}));
      }

      my $list = $cur->{pendingDecisions} || [];
      if (length($dedupe)) {
        for my $ex (@$list) {
          if (($ex->{status} // "pending") eq "pending" && ($ex->{threadId} // "") eq $tid && ($ex->{dedupeKey} // "") eq $dedupe) {
            $ex->{lastSeenAt} = $now;
            $cur->{updatedAt} = $now;
            $commit_plain_atomically->($st_file, $cur);
            out_line("DEDUPLICATED=1");
            out_line("PENDING_ID=$ex->{id}");
            out_line("PENDING_DECISIONS_COUNT=" . $count_pending->($list));
            exit 0;
          }
        }
      }
      my $next_num = scalar(@$list) + 1;
      my $id = sprintf("PD-%03d", $next_num);
      push @$list, {
        id                => $id,
        recordedAt        => $now,
        lastSeenAt        => $now,
        threadId          => $tid,
        threadLink        => $tlink,
        branch            => $branch,
        category          => $cat,
        blockingPoint     => $bp,
        riskReason        => $rreason,
        impactAnalysis    => $impact,
        options           => $opts,
        recommendedOption => $rec,
        status            => "pending",
        dedupeKey         => $dedupe,
        %evidence,
      };
      $cur->{pendingDecisions} = $list;
      $cur->{updatedAt} = $now;
      $commit_plain_atomically->($st_file, $cur);
      out_line("DEDUPLICATED=0");
      out_line("PENDING_ID=$id");
      out_line("PENDING_DECISIONS_COUNT=" . $count_pending->($list));
      exit 0;
    }

    if ($op eq "record-patrol") {
      my ($st_file, $want_sid, $in_file, $now) = @ARGV;
      fail2("autonomous mode is not active (no state file)") unless -f $st_file;
      my $cur = $load_state_plain->($st_file);
      fail2("autonomous mode is not active (disabled)") unless $cur->{enabled};
      fail2("sessionId mismatch (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)")
        unless ($cur->{sessionId} // "") eq $want_sid;

      my $in_ast = $read_typed_file->($in_file, "patrol input");
      fail2("patrol input must be a JSON object") unless $in_ast->[0] eq "obj";
      my $h = $in_ast->[1];
      my $checked   = exists $h->{threadsChecked}            ? $req_uint->($h->{threadsChecked}, "threadsChecked")                       : 0;
      my $recovered = exists $h->{forgottenReportsRecovered} ? $req_uint->($h->{forgottenReportsRecovered}, "forgottenReportsRecovered") : 0;
      my $auto_cnt  = exists $h->{autoDecisionsMade}         ? $req_uint->($h->{autoDecisionsMade}, "autoDecisionsMade")                 : 0;
      my $pend_cnt  = exists $h->{pendingAdded}              ? $req_uint->($h->{pendingAdded}, "pendingAdded")                           : 0;
      my $summary   = $req_nonempty_str->($h->{summary}, "summary");
      my @threads;
      if (exists $h->{activeThreads}) {
        fail2("activeThreads must be a JSON array") unless $h->{activeThreads}[0] eq "arr";
        for my $i (0 .. $#{$h->{activeThreads}[1]}) {
          my $ta = $h->{activeThreads}[1][$i];
          fail2("activeThreads[$i] must be an object") unless $ta->[0] eq "obj";
          my $th = $ta->[1];
          push @threads, {
            threadId => $opt_str->($th, "threadId", "activeThreads[$i]"),
            link     => $opt_str->($th, "link", "activeThreads[$i]"),
            title    => $opt_str->($th, "title", "activeThreads[$i]"),
            branch   => $opt_str->($th, "branch", "activeThreads[$i]"),
            stage    => $opt_str->($th, "stage", "activeThreads[$i]"),
            status   => $req_nonempty_str->($th->{status}, "activeThreads[$i].status"),
          };
        }
      }
      my $list = $cur->{patrols} || [];
      my $seq = scalar(@$list) + 1;
      push @$list, {
        seq                       => $seq,
        at                        => $now,
        threadsChecked            => $checked,
        forgottenReportsRecovered => $recovered,
        autoDecisionsMade         => $auto_cnt,
        pendingAdded              => $pend_cnt,
        summary                   => $summary,
        activeThreads             => \@threads,
      };
      $cur->{patrols} = $list;
      $cur->{updatedAt} = $now;
      $commit_plain_atomically->($st_file, $cur);
      out_line("PATROL_SEQ=$seq");
      out_line("PATROL_COUNT=$seq");
      exit 0;
    }

    # Image paths of a waiver. The object of a refused one can have any shape.
    my $waiver_lines = sub {
      my ($d) = @_;
      my $list = $d;
      for my $k (qw(visualWaiver request findings)) { $list = ref($list) eq "HASH" ? $list->{$k} : undef; }
      return () unless ref($list) eq "ARRAY";
      return map {
        my $f = $_;
        my ($before, $after) = map { ref($f->{$_}) eq "HASH" ? $f->{$_}{path} : undef } qw(before after);
        "- **发现 " . $md_cell->($f->{id}) . "**：" . $md_cell->($f->{cell}) . "；修复前 " . $md_cell->($before) . "；修复后 " . $md_cell->($after);
      } grep { ref($_) eq "HASH" } @$list;
    };

    my $render_report_md = sub {
      my ($cur) = @_;
      my $sid = $cur->{sessionId} // "—";
      my $status_zh = $cur->{enabled} ? "运行中（实时快照）" : "已关闭";
      my $scope_lbl = $cur->{scopeLabel} // $cur->{projectKey} // "—";
      my $coord_disp = length($cur->{coordinatorLink} // "") ? $cur->{coordinatorLink} : ($cur->{coordinatorThreadId} || $cur->{coordinatorKey} || "default");
      my $tbr = $cur->{targetBranch} || "—";
      my $amt_list = $cur->{allowMergeTargets} || [];
      my $amt_disp = @$amt_list ? join(", ", map { "`$_`" } @$amt_list) : "（未授权 PR 自动合并）";
      my $en_at = $cur->{enabledAt} || "—";
      my $dis_at = $cur->{disabledAt} || "—";
      my $tid = $cur->{schedule}{scheduledTaskId} || "（未绑定）";
      my $cst = $cur->{schedule}{cleanupStatus} || "unset";
      my $cnote = $cur->{schedule}{cleanupNote} || "";
      my $ads = $cur->{autoDecisions} || [];
      my $pds = $cur->{pendingDecisions} || [];
      my $pats = $cur->{patrols} || [];
      my $waiting = $count_pending->($pds);
      my $handled = @$pds - $waiting;

      my ($hi_cnt, $med_cnt, $low_cnt) = (0, 0, 0);
      for my $d (@$ads) {
        my $rl = $d->{riskLevel} // "low";
        if ($rl eq "high") { $hi_cnt++; }
        elsif ($rl eq "medium") { $med_cnt++; }
        else { $low_cnt++; }
      }

      my @lines;
      my $add = sub { push @lines, $_[0]; };
      $add->("# 自主模式（Autonomous Mode）审计报告");
      $add->("");
      $add->("- **会话 ID**：`$sid`（状态：$status_zh）");
      $add->("- **项目 / 目标分支**：`$scope_lbl` / `$tbr`");
      $add->("- **允许 PR 自动合并的目标分支白名单**：$amt_disp");
      $add->("- **统筹会话**：$coord_disp");
      $add->("- **时间范围**：`$en_at` → `$dis_at`");
      $add->("- **决策概览**：共 `" . scalar(@$ads) . "` 项（高风险 `$hi_cnt` · 中风险 `$med_cnt` · 低风险 `$low_cnt`）｜物理阻塞 `$waiting` 项｜巡检 `" . scalar(@$pats) . "` 次");
      $add->("");

      my %risk_zh = (low => "低风险", medium => "中风险", high => "高风险");
      $add->("## 清单 A：自主模式期间已替用户决策事项（共 " . scalar(@$ads) . " 项）");
      $add->("");
      if (@$ads == 0) {
        $add->("（无）");
      } else {
        for my $d (@$ads) {
          my $rl = $d->{riskLevel} // "low";
          my $rl_zh = $risk_zh{$rl} // $rl;
          my $cat_st = "`" . ($d->{category} // "general-decision") . "`" . (length($d->{stage} // "") ? " / `" . $d->{stage} . "`" : "");
          $add->("### " . ($d->{id} // "AD") . " · " . ($d->{summary} // "自主决策") . "（$rl_zh · $cat_st）");
          $add->("- **时间 (UTC)**：`" . ($d->{decidedAt} // "—") . "`");
          $add->("- **线程**：" . ($d->{threadLink} || $d->{threadId} || "—") . (length($d->{branch} // "") ? "（分支：`$d->{branch}`）" : ""));
          my $aopts = (ref($d->{availableOptions}) eq "ARRAY") ? $d->{availableOptions} : [];
          if (@$aopts > 0) {
            $add->("- **当时全部可选项**：");
            my $idx = 1;
            for my $opt (@$aopts) {
              my $opt_line = $opt // "";
              $opt_line =~ s/\r?\n/ /g;
              $add->("  $idx. $opt_line");
              $idx++;
            }
          } else {
            $add->("- **当时全部可选项**：（历史会话未记录）");
          }
          $add->("- **采纳的推荐方案**：" . ($d->{recommendedChoice} // "—"));
          $add->("- **决策理由**：" . ($d->{rationale} // "—"));
          $add->("- **可验证凭证**：" . $fmt_evidence->($d->{evidence}));
          $add->($_) for $waiver_lines->($d);
          $add->("");
        }
      }
      $add->("");

      my $refused = $cur->{refusedWaivers} || [];
      if (@$refused) {
        $add->("## 已拒绝的视觉豁免");
        $add->("");
        $add->("以下请求未被采纳，共 " . scalar(@$refused) . " 项。");
        $add->("");
        for my $d (@$refused) {
          $add->("### $d->{id} · $d->{summary}");
          $add->("- **时间 (UTC)**：`$d->{refusedAt}`");
          $add->("- **线程**：$d->{threadLink}" . (length($d->{branch}) ? "（分支：`$d->{branch}`）" : ""));
          $add->("- **豁免请求**：`$d->{dedupeKey}`（类别：`$d->{category}`）");
          $add->("- **请求的方案（未采纳）**：" . $md_cell->($d->{recommendedChoice}));
          $add->("- **当时全部可选项**：" . $md_cell->(join(" / ", @{$d->{availableOptions}})));
          $add->("- **拒绝原因**：" . $md_cell->($d->{reason}));
          $add->("- **下一步**：" . ($d->{next} eq "worker-fix" ? "修复界面" : "等待用户决定"));
          $add->("- **可验证凭证**：" . $fmt_evidence->($d->{evidence}));
          $add->($_) for $waiver_lines->($d);
          $add->("");
        }
      }

      $add->("## 清单 B：物理阻塞待用户介入事项（共 " . scalar(@$pds) . " 项" . ($handled ? "，已处理 $handled 项" : "") . "）");
      $add->("");
      if (@$pds == 0) {
        $add->("（无）");
      } else {
        for my $p (@$pds) {
          my $opts_str = join(" / ", @{$p->{options} || []});
          $add->("### " . ($p->{id} // "PD") . " · " . ($p->{blockingPoint} // "物理阻塞") . "（`" . ($p->{category} // "external-blocker-requires-human") . "`）");
          $add->("- **时间 (UTC)**：`" . ($p->{recordedAt} // "—") . "`（最近巡检确认：`" . ($p->{lastSeenAt} // "—") . "`）");
          $add->("- **线程**：" . ($p->{threadLink} || $p->{threadId} || "—") . (length($p->{branch} // "") ? "（分支：`$p->{branch}`）" : ""));
          $add->("- **阻塞原因**：" . ($p->{riskReason} // "—"));
          $add->("- **影响分析**：" . ($p->{impactAnalysis} // "—"));
          if (($p->{status} // "pending") eq "resolved") {
            $add->("- **当前状态**：已处理（`" . ($p->{resolvedAt} // "—") . "`）");
            $add->("- **处理依据**：" . $md_cell->($p->{resolutionEvidence}));
          } else {
            $add->("- **当前状态**：`" . ($p->{status} // "pending") . "`（已安全暂停等待用户介入）");
          }
          $add->("- **待选方案**：$opts_str");
          $add->("- **Agent 推荐项**：" . ($p->{recommendedOption} // "—"));
          $add->("- **依据**：" . $fmt_evidence->($p->{evidence})) if $p->{evidence};
          $add->("");
        }
      }

      $add->("## 巡检与清理回执");
      $add->("");
      my $cst_line = "`$cst`";
      if ($cst eq "failed") {
        $cst_line .= " ⚠️ **告警：定时任务删除失败，请手动在 T3 Code 删除 `$tid`！**";
      }
      $cst_line .= "（$cnote）" if length($cnote);
      $add->("- **定时巡检任务 ID**：`$tid`");
      $add->("- **定时任务清理状态**：$cst_line");
      $add->("- **轮询巡检次数**：`" . scalar(@$pats) . "` 次（间隔 `" . ($cur->{schedule}{intervalMs} // 3600000) . "` ms）");
      if (@$pats > 0) {
        my $last = $pats->[-1];
        $add->("- **最近一次巡检心跳**：第 $last->{seq} 次 @ `" . ($last->{at} // "—") . "` — 检查 $last->{threadsChecked} 个线程，补录漏报 $last->{forgottenReportsRecovered} 个，自动代决 $last->{autoDecisionsMade} 项，入队物理阻塞 $last->{pendingAdded} 项；摘要：" . ($last->{summary} // "—"));
      } else {
        $add->("- **最近一次巡检心跳**：（期间尚未触发定时轮询）");
      }
      if (length($cur->{groupId} // "")) {
        my $idle = $cur->{idleHeartbeats} || [];
        $add->("- **巡检状态**：" . (($cur->{patrolState} // "active") eq "idle_paused" ? "空闲暂停" : "巡检中"));
        my @kinds = (["openTasks", "未完成任务"], ["openDecisions", "待决策"], ["openCommands", "未完成命令"],
                     ["pendingDeliveries", "待处理投递"], ["openPullRequests", "未合并 PR"]);
        for my $h (@$idle) {
          $add->("- **发现空闲**：`" . $md_cell->($h->{at}) . "` — 定时任务 `" . $md_cell->($h->{scheduledTaskId}) . "`；"
            . join("，", map { "$_->[1] " . $md_cell->(($h->{counts} || {})->{$_->[0]}) } @kinds));
        }
      }
      $add->("");

      my $threads = $cur->{finalActiveThreads} || [];
      if (@$threads == 0 && @$pats > 0) {
        $threads = $pats->[-1]{activeThreads} || [];
      }
      $add->("### 当前活跃线程状态快照");
      $add->("");
      if (@$threads == 0) {
        $add->("（无记录的活跃线程快照）");
      } else {
        $add->("| 线程 | 标题 | 分支 | 阶段 | 状态 |");
        $add->("|---|---|---|---|---|");
        for my $t (@$threads) {
          $add->(sprintf("| %s | %s | %s | %s | %s |",
            $md_cell->($t->{link} || $t->{threadId}),
            $md_cell->($t->{title}),
            $md_cell->($t->{branch}),
            $md_cell->($t->{stage}),
            $md_cell->($t->{status}),
          ));
        }
      }

      my $md = join("\n", @lines) . "\n";
      my $stats = {
        total   => scalar(@$ads),
        high    => $hi_cnt,
        medium  => $med_cnt,
        low     => $low_cnt,
        pending => $waiting,
        patrols => scalar(@$pats),
      };
      return ($md, $stats);
    };

    if ($op eq "disable") {
      my ($st_file, $archive_dir, $reports_dir, $want_sid, $cleanup_st, $cleanup_note_raw, $threads_file, $now) = @ARGV;
      my $cleanup_note = $dec_utf8->($cleanup_note_raw);
      if (!-f $st_file) {
        out_line("IDEMPOTENT_NOOP=1");
        out_line("ACTIVE=0");
        out_line("LAST_SESSION_ID=");
        exit 0;
      }
      my $cur = $load_state_plain->($st_file);
      if (!$cur->{enabled}) {
        if (length($want_sid) && ($cur->{sessionId} // "") ne $want_sid) {
          fail2("sessionId mismatch on already-disabled state (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)");
        }
        my $ex_sid = $cur->{sessionId} // "";
        my $ex_rep = length($ex_sid) ? "$reports_dir/$ex_sid.md" : "";
        out_line("IDEMPOTENT_NOOP=1");
        out_line("ACTIVE=0");
        out_line("LAST_SESSION_ID=$ex_sid");
        out_line("SCHEDULED_TASK_ID=" . ($cur->{schedule}{scheduledTaskId} // ""));
        out_line("SCHEDULE_CLEANUP_STATUS=" . ($cur->{schedule}{cleanupStatus} // "unset"));
        out_line("REPORT_FILE=$ex_rep") if length($ex_rep) && -f $ex_rep;
        exit 0;
      }
      if (length($want_sid) && ($cur->{sessionId} // "") ne $want_sid) {
        fail2("sessionId mismatch (stored=" . ($cur->{sessionId} // "") . ", got=$want_sid)");
      }
      my $bound_tid = $cur->{schedule}{scheduledTaskId} // "";
      my %valid_cs = map { $_ => 1 } qw(deleted not-found failed none);
      if (length($bound_tid)) {
        if (!length($cleanup_st) || $cleanup_st eq "none") {
          fail2("bound scheduledTaskId '\''$bound_tid'\'' must be deleted first via delete_scheduled_task, then pass --schedule-cleanup-status deleted|not-found|failed");
        }
        fail2("invalid --schedule-cleanup-status '\''$cleanup_st'\''") unless $valid_cs{$cleanup_st};
      } else {
        $cleanup_st = "none" unless length($cleanup_st);
        fail2("invalid --schedule-cleanup-status '\''$cleanup_st'\''") unless $valid_cs{$cleanup_st};
      }

      if (length($threads_file) && -s $threads_file) {
        my $ta = $read_typed_file->($threads_file, "active threads input");
        fail2("active threads input must be a JSON array") unless $ta->[0] eq "arr";
        my @ft;
        for my $i (0 .. $#{$ta->[1]}) {
          my $item = $ta->[1][$i];
          fail2("activeThreads[$i] must be a JSON object") unless $item->[0] eq "obj";
          my $th = $item->[1];
          push @ft, {
            threadId => $opt_str->($th, "threadId", "activeThreads[$i]"),
            link     => $opt_str->($th, "link", "activeThreads[$i]"),
            title    => $opt_str->($th, "title", "activeThreads[$i]"),
            branch   => $opt_str->($th, "branch", "activeThreads[$i]"),
            stage    => $opt_str->($th, "stage", "activeThreads[$i]"),
            status   => $req_nonempty_str->($th->{status}, "activeThreads[$i].status"),
          };
        }
        $cur->{finalActiveThreads} = \@ft;
      }

      $cur->{enabled} = JSON::PP::false;
      $cur->{status} = "disabled";
      delete $cur->{patrolOperation};
      $cur->{disabledAt} = $now;
      $cur->{updatedAt} = $now;
      $cur->{schedule}{cleanupStatus} = $cleanup_st;
      $cur->{schedule}{cleanupAt} = $now;
      $cur->{schedule}{cleanupNote} = $cleanup_note;

      my $sid = $cur->{sessionId} // "unknown";
      my $arch_file = "$archive_dir/$sid.json";
      my $rep_file = "$reports_dir/$sid.md";
      my ($md_str, $stats) = $render_report_md->($cur);
      $commit_plain_atomically->($arch_file, $cur);
      $commit_plain_atomically->($st_file, $cur);
      $write_bytes_atomically->($rep_file, Encode::encode("UTF-8", $md_str));

      out_line("IDEMPOTENT_NOOP=0");
      out_line("ACTIVE=0");
      out_line("SESSION_ID=$sid");
      out_line("SCHEDULED_TASK_ID=$bound_tid");
      out_line("SCHEDULE_CLEANUP_STATUS=$cleanup_st");
      out_line("AUTO_DECISIONS_COUNT=$stats->{total}");
      out_line("HIGH_RISK_COUNT=$stats->{high}");
      out_line("MEDIUM_RISK_COUNT=$stats->{medium}");
      out_line("LOW_RISK_COUNT=$stats->{low}");
      out_line("PENDING_DECISIONS_COUNT=$stats->{pending}");
      out_line("PATROL_COUNT=$stats->{patrols}");
      out_line("ARCHIVE_FILE=$arch_file");
      out_line("REPORT_FILE=$rep_file");
      exit 0;
    }

    if ($op eq "status") {
      my ($st_file, $proj_key, $coord_key, $want_group, $want_tref, $want_sess, $group_closed) = @ARGV;
      $want_group = $dec_utf8->($want_group);
      $want_tref  = $dec_utf8->($want_tref);
      $want_sess  = $dec_utf8->($want_sess);
      $group_closed //= "0";
      if (!-f $st_file) {
        out_line("ACTIVE=0");
        out_line("EXISTS=0");
        out_line("PROJECT_KEY=$proj_key");
        out_line("COORD_KEY=$coord_key");
        out_line("GROUP_ID=$want_group") if length($want_group);
        out_line("TARGET_REF=$want_tref") if length($want_tref);
        out_line("GROUP_CLOSED=1") if $group_closed eq "1";
        out_line("SESSION_ID=");
        out_line("SCHEDULED_TASK_ID=");
        out_line("AUTO_DECISIONS_COUNT=0");
        out_line("PENDING_DECISIONS_COUNT=0");
        out_line("PATROL_COUNT=0");
        out_line("STATE_FILE=$st_file");
        exit 0;
      }
      my $cur = $load_state_plain->($st_file);
      my $mismatch = 0;
      $mismatch = 1 if length($want_group) && ($cur->{groupId} // "") ne $want_group;
      $mismatch = 1 if length($want_tref) && ($cur->{targetRef} // "") ne $want_tref;
      $mismatch = 1 if length($want_sess) && ($cur->{sessionId} // "") ne $want_sess;
      my $is_closed = ($group_closed eq "1") ? 1 : 0;
      my $is_active = (!$mismatch && !$is_closed && $cur->{enabled}) ? 1 : 0;
      out_line("ACTIVE=$is_active");
      out_line("MISMATCH=1") if $mismatch;
      out_line("GROUP_CLOSED=1") if $is_closed;
      out_line("EXISTS=1");
      out_line("STATUS=" . ($is_closed ? "group_closed" : ($cur->{status} // "")));
      out_line("PROJECT_KEY=" . ($cur->{projectKey} // $proj_key));
      out_line("COORD_KEY=" . ($cur->{coordinatorKey} // $coord_key));
      out_line("GROUP_ID=" . ($cur->{groupId} // "")) if length($cur->{groupId} // "");
      out_line("TARGET_REF=" . ($cur->{targetRef} // "")) if length($cur->{targetRef} // "");
      out_line("SESSION_ID=" . ($cur->{sessionId} // ""));
      out_line("COORDINATOR_THREAD_ID=" . ($cur->{coordinatorThreadId} // ""));
      out_line("TARGET_BRANCH=" . ($cur->{targetBranch} // ""));
      out_line("ALLOW_MERGE_TARGETS=" . join(",", @{$cur->{allowMergeTargets} || []}));
      out_line("ENABLED_AT=" . ($cur->{enabledAt} // ""));
      out_line("DISABLED_AT=" . ($cur->{disabledAt} // ""));
      out_line("SCHEDULED_TASK_ID=" . ($cur->{schedule}{scheduledTaskId} // ""));
      out_line("SCHEDULE_CLEANUP_STATUS=" . ($cur->{schedule}{cleanupStatus} // "unset"));
      out_line("PATROL_INTERVAL_MS=" . ($cur->{schedule}{intervalMs} // 3600000));
      out_line("PATROL_COUNT=" . scalar(@{$cur->{patrols} || []}));
      out_line("AUTO_DECISIONS_COUNT=" . scalar(@{$cur->{autoDecisions} || []}));
      out_line("PENDING_DECISIONS_COUNT=" . $count_pending->($cur->{pendingDecisions}));
      out_line("STATE_FILE=$st_file");
      $patrol_lines->($cur) if $is_active;
      exit 0;
    }

    if ($op eq "show") {
      my ($st_file, $want_group, $want_tref, $want_sess, $group_closed) = @ARGV;
      $want_group = $dec_utf8->($want_group);
      $want_tref  = $dec_utf8->($want_tref);
      $want_sess  = $dec_utf8->($want_sess);
      $group_closed //= "0";
      if (!-f $st_file) {
        if (length($want_group)) {
          print STDOUT $J->encode({ ACTIVE => 0, enabled => JSON::PP::false, groupId => $want_group, targetRef => $want_tref, reason => ($group_closed eq "1" ? "group_closed" : "session_missing") });
          exit 0;
        }
        fail2("session state file not found ($st_file)");
      }
      my $cur = $load_state_plain->($st_file);
      if (length($want_group)) {
        my $mismatch = 0;
        $mismatch = 1 if ($cur->{groupId} // "") ne $want_group;
        $mismatch = 1 if length($want_tref) && ($cur->{targetRef} // "") ne $want_tref;
        $mismatch = 1 if length($want_sess) && ($cur->{sessionId} // "") ne $want_sess;
        if ($mismatch || $group_closed eq "1" || !$cur->{enabled}) {
          my $rsn = $mismatch ? "identity_mismatch" : ($group_closed eq "1" ? "group_closed" : "disabled");
          print STDOUT $J->encode({ ACTIVE => 0, enabled => JSON::PP::false, groupClosed => ($group_closed eq "1" ? JSON::PP::true : JSON::PP::false), groupId => ($cur->{groupId} // ""), targetRef => ($cur->{targetRef} // ""), sessionId => ($cur->{sessionId} // ""), scheduledTaskId => ($cur->{schedule}{scheduledTaskId} // ""), reason => $rsn });
          exit 0;
        }
        $cur = { %$cur, ACTIVE => 1 };
      }
      $cur = { %$cur, PATROL_STATE => $cur->{patrolState} // "active" } if $cur->{enabled};
      print STDOUT $J->encode($cur);
      exit 0;
    }

    if ($op eq "report") {
      my ($st_file, $arch_file, $reports_dir, $out_file_raw, $to_stdout, $want_group, $want_tref, $want_sess) = @ARGV;
      $want_group = $dec_utf8->($want_group);
      $want_tref  = $dec_utf8->($want_tref);
      $want_sess  = $dec_utf8->($want_sess);
      my $check_identity = sub {
        my ($d) = @_;
        return 0 if length($want_group) && ($d->{groupId} // "") ne $want_group;
        return 0 if length($want_tref) && ($d->{targetRef} // "") ne $want_tref;
        return 0 if length($want_sess) && ($d->{sessionId} // "") ne $want_sess;
        return 1;
      };
      my $cur;
      if (length($arch_file) && -f $arch_file && !-l $arch_file) {
        my $cand = $load_state_plain->($arch_file);
        if ($check_identity->($cand)) {
          $cur = $cand;
        }
      }
      if (!$cur && -f $st_file && !-l $st_file) {
        my $cand = $load_state_plain->($st_file);
        if ($check_identity->($cand)) {
          $cur = $cand;
        }
      }
      if (!$cur) {
        fail2("no matching autonomous mode session found to report (group=$want_group targetRef=$want_tref session=$want_sess)");
      }
      my ($md_str, $stats) = $render_report_md->($cur);
      if ($to_stdout) {
        print STDOUT Encode::encode("UTF-8", $md_str);
        exit 0;
      }
      my $sid = $cur->{sessionId} // "unknown";
      my $dst = length($out_file_raw) ? $out_file_raw : "$reports_dir/$sid.md";
      $write_bytes_atomically->($dst, Encode::encode("UTF-8", $md_str));
      out_line("SESSION_ID=$sid");
      out_line("STATUS=" . ($cur->{status} // ($cur->{enabled} ? "active" : "disabled")));
      out_line("REPORT_FILE=$dst");
      out_line("AUTO_DECISIONS_COUNT=$stats->{total}");
      out_line("HIGH_RISK_COUNT=$stats->{high}");
      out_line("MEDIUM_RISK_COUNT=$stats->{medium}");
      out_line("LOW_RISK_COUNT=$stats->{low}");
      out_line("PENDING_DECISIONS_COUNT=$stats->{pending}");
      out_line("PATROL_COUNT=$stats->{patrols}");
      out_line("SCHEDULED_TASK_ID=" . ($cur->{schedule}{scheduledTaskId} // ""));
      out_line("SCHEDULE_CLEANUP_STATUS=" . ($cur->{schedule}{cleanupStatus} // "unset"));
      exit 0;
    }

    fail2("unknown internal op '\''$op'\''");
  ' -- "$@"
}

# The session is already disabled and saved, so nothing here may fail the command or delay another session:
# the slot lock (fd 9) is released first, and the renderer limits its own running time.
write_offline_page() {
  _wop_sid=$(printf '%s\n' "$1" | sed -n 's/^SESSION_ID=//p; s/^LAST_SESSION_ID=//p' | head -n 1)
  [ -n "$_wop_sid" ] || return 0
  exec 9>&-
  unset T3_AUTO_LOCK_HELD
  _wop_line=$(python3 -I -B "$(dirname "$(self_path)")/t3-autonomous-panel.py" snapshot --repo="$(pwd -P)" \
    --scope="$SCOPE_ARG" --session="$_wop_sid" 2>/dev/null </dev/null) || _wop_line=""
  case "$_wop_line" in
    HTML_REPORT_FILE=/*) printf '%s\n' "$_wop_line" ;;
    *) printf 'HTML_REPORT_STATUS=failed\n' ;;
  esac
}

# Point a grouped caller to the patrol check. The record is saved, so nothing here may fail the command, and the check
# takes the slot lock itself: fd 9 is closed before the helper starts.
print_patrol_pointer() {
  [ -n "$RESOLVED_GROUP_ID" ] || return 0
  exec 9>&-
  unset T3_AUTO_LOCK_HELD
  python3 -I -B "$(dirname "$(self_path)")/t3-autonomous-patrol.py" pointer "$1" --group="$RESOLVED_GROUP_ID" \
    --target-ref="$RESOLVED_TARGET_REF" --session="$SESS_ARG" 2>/dev/null </dev/null || true
}

# ---------------------------------------------------------------- CLI ----

[ $# -ge 1 ] || die "usage: t3-autonomous-state.sh <path|status|show|enable|bind-schedule|evaluate-risk|record-decision|record-standing-decision|queue-pending|record-patrol|patrol-check|resolve-pending|disable|report|panel> [args...]"
CMD="$1"; shift

# These two parse their own options and take their own locks.
case "$CMD" in
  patrol-check|resolve-pending)
    exec python3 -I -B "$(dirname "$(self_path)")/t3-autonomous-patrol.py" "$CMD" "$@" ;;
esac

# Parse common + command-specific flags cleanly
SCOPE_ARG=""
COORD_ARG=""
COORD_LINK_ARG=""
GROUP_ARG=""
LEAD_ARG=""
LEAD_GIVEN=0
TARGET_REF_ARG=""
SESS_ARG=""
TARGET_BRANCH_ARG=""
ALLOW_MERGE_TARGETS_ARG=""
DISABLE_PR_MERGE_ARG=0
INTERVAL_MS_ARG=""
NOTE_ARG=""
SCHED_TID_ARG=""
CRID_ARG=""
DEDUPE_KEY_ARG=""
NEXT_RUN_ARG=""
FILE_ARG=""
JSON_ARG=""
CLEANUP_STATUS_ARG=""
CLEANUP_NOTE_ARG=""
THREADS_FILE_ARG=""
THREADS_JSON_ARG=""
OUTPUT_FILE_ARG=""
STDOUT_REPORT_ARG=0
RULES_ONLY_ARG=0
T3_PREVIEW_ARG=0

# Save original args for lock re-exec
ORIG_ARGS=("$CMD")
for _a in "$@"; do
  ORIG_ARGS+=("$_a")
done

while [ $# -gt 0 ]; do
  case "$1" in
    --scope)                   [ $# -ge 2 ] || die "--scope requires a value"; SCOPE_ARG="$2"; shift 2 ;;
    --coordinator)             [ $# -ge 2 ] || die "--coordinator requires a value"; COORD_ARG="$2"; shift 2 ;;
    --coordinator-link)        [ $# -ge 2 ] || die "--coordinator-link requires a value"; COORD_LINK_ARG="$2"; shift 2 ;;
    --group)                   [ $# -ge 2 ] || die "--group requires a value"; GROUP_ARG="$2"; shift 2 ;;
    --lead)                    [ $# -ge 2 ] || die "--lead requires a value"; LEAD_ARG="$2"; LEAD_GIVEN=1; shift 2 ;;
    --target-ref)              [ $# -ge 2 ] || die "--target-ref requires a value"; TARGET_REF_ARG="$2"; shift 2 ;;
    --session)                 [ $# -ge 2 ] || die "--session requires a value"; SESS_ARG="$2"; shift 2 ;;
    --target-branch)           [ $# -ge 2 ] || die "--target-branch requires a value"; TARGET_BRANCH_ARG="$2"; shift 2 ;;
    --allow-merge-targets)     [ $# -ge 2 ] || die "--allow-merge-targets requires a value"; ALLOW_MERGE_TARGETS_ARG="$2"; shift 2 ;;
    --disable-pr-auto-merge)   DISABLE_PR_MERGE_ARG=1; shift ;;
    --interval-ms)             [ $# -ge 2 ] || die "--interval-ms requires a value"; INTERVAL_MS_ARG="$2"; shift 2 ;;
    --note)                    [ $# -ge 2 ] || die "--note requires a value"; NOTE_ARG="$2"; shift 2 ;;
    --scheduled-task-id)       [ $# -ge 2 ] || die "--scheduled-task-id requires a value"; SCHED_TID_ARG="$2"; shift 2 ;;
    --client-request-id)       [ $# -ge 2 ] || die "--client-request-id requires a value"; CRID_ARG="$2"; shift 2 ;;
    --dedupe-key)              [ $# -ge 2 ] || die "--dedupe-key requires a value"; DEDUPE_KEY_ARG="$2"; shift 2 ;;
    --next-run-at)             [ $# -ge 2 ] || die "--next-run-at requires a value"; NEXT_RUN_ARG="$2"; shift 2 ;;
    --file)                    [ $# -ge 2 ] || die "--file requires a value"; FILE_ARG="$2"; shift 2 ;;
    --json)                    [ $# -ge 2 ] || die "--json requires a value"; JSON_ARG="$2"; shift 2 ;;
    --schedule-cleanup-status) [ $# -ge 2 ] || die "--schedule-cleanup-status requires a value"; CLEANUP_STATUS_ARG="$2"; shift 2 ;;
    --schedule-cleanup-note)   [ $# -ge 2 ] || die "--schedule-cleanup-note requires a value"; CLEANUP_NOTE_ARG="$2"; shift 2 ;;
    --active-threads-file)     [ $# -ge 2 ] || die "--active-threads-file requires a value"; THREADS_FILE_ARG="$2"; shift 2 ;;
    --active-threads-json)     [ $# -ge 2 ] || die "--active-threads-json requires a value"; THREADS_JSON_ARG="$2"; shift 2 ;;
    --output)                  [ $# -ge 2 ] || die "--output requires a value"; OUTPUT_FILE_ARG="$2"; shift 2 ;;
    --stdout)                  STDOUT_REPORT_ARG=1; shift ;;
    --rules-only|--t3-preview)
      [ "$CMD" = panel ] || die "unknown argument: $1"
      if [ "$1" = --rules-only ]; then RULES_ONLY_ARG=1; else T3_PREVIEW_ARG=1; fi
      shift ;;
    -h|--help)                 sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)                         die "unknown argument: $1" ;;
  esac
done

if [ -n "$SESS_ARG" ]; then
  validate_session_id_token "$SESS_ARG" || die "invalid --session token: $SESS_ARG"
fi

if [ "$CMD" = "evaluate-facts" ]; then
  _tmp=$(mktemp "${TMPDIR:-/tmp}/t3-auto-facts.XXXXXX") || die "cannot create temp file"
  trap 'rm -f "$_tmp"' EXIT
  read_json_input_to_file "$FILE_ARG" "$JSON_ARG" "$_tmp"
  run_auto_perl evaluate-facts "$_tmp"
  exit $?
fi

resolve_project_context "$SCOPE_ARG"

case "$CMD" in
  path)
    discover_session_target "$COORD_ARG" "$SESS_ARG" "read" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      printf 'AMBIGUOUS=1\nACTIVE_SESSIONS=%s\nPROJECT_KEY=%s\n' "$DISCOVERY_ACTIVE_LIST" "$PROJECT_KEY"
      exit 0
    fi
    _ex=0; [ -f "$RESOLVED_STATE_FILE" ] && _ex=1
    printf 'PROJECT_KEY=%s\nCOORD_KEY=%s\nSTATE_FILE=%s\nLOCK_FILE=%s\nEXISTS=%s\n' \
      "$PROJECT_KEY" "$RESOLVED_COORD_KEY" "$RESOLVED_STATE_FILE" "$RESOLVED_LOCK_FILE" "$_ex"
    if [ -n "$RESOLVED_GROUP_ID" ]; then
      printf 'GROUP_ID=%s\nTARGET_REF=%s\n' "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF"
    fi
    ;;

  status)
    discover_session_target "$COORD_ARG" "$SESS_ARG" "read" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      printf 'ACTIVE=0\nAMBIGUOUS=1\nACTIVE_SESSIONS=%s\nPROJECT_KEY=%s\n' "$DISCOVERY_ACTIVE_LIST" "$PROJECT_KEY"
      exit 0
    fi
    _target="$RESOLVED_STATE_FILE"
    if [ -n "$RESOLVED_ARCHIVE_FILE" ] && [ ! -f "$_target" ]; then
      _target="$RESOLVED_ARCHIVE_FILE"
    fi
    _gclosed=0
    if [ -n "$RESOLVED_GROUP_ID" ] && [ -n "$GIT_COMMON_DIR" ] && [ -d "$GIT_COMMON_DIR/t3-project-groups-v1/groups" ]; then
      if ! _gst=$(lookup_group_status_readonly "$GIT_COMMON_DIR" "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" 2>/dev/null) || [ "$_gst" != "active" ]; then
        _gclosed=1
      fi
    fi
    run_auto_perl status "$_target" "$PROJECT_KEY" "$RESOLVED_COORD_KEY" "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" "$SESS_ARG" "$_gclosed"
    ;;

  show)
    discover_session_target "$COORD_ARG" "$SESS_ARG" "read" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    _target="$RESOLVED_STATE_FILE"
    if [ -n "$RESOLVED_ARCHIVE_FILE" ] && [ -z "$RESOLVED_GROUP_ID" ]; then
      _target="$RESOLVED_ARCHIVE_FILE"
    fi
    _gclosed=0
    if [ -n "$RESOLVED_GROUP_ID" ] && [ -n "$GIT_COMMON_DIR" ] && [ -d "$GIT_COMMON_DIR/t3-project-groups-v1/groups" ]; then
      if ! _gst=$(lookup_group_status_readonly "$GIT_COMMON_DIR" "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" 2>/dev/null) || [ "$_gst" != "active" ]; then
        _gclosed=1
      fi
    fi
    run_auto_perl show "$_target" "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" "$SESS_ARG" "$_gclosed"
    ;;

  report)
    discover_session_target "$COORD_ARG" "$SESS_ARG" "read" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    run_auto_perl report "$RESOLVED_STATE_FILE" "$RESOLVED_ARCHIVE_FILE" "$REPORTS_DIR" \
      "$OUTPUT_FILE_ARG" "$STDOUT_REPORT_ARG" "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" "$SESS_ARG"
    ;;

  evaluate-risk)
    discover_session_target "$COORD_ARG" "$SESS_ARG" "read" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      printf 'ACTIVE=0\nAMBIGUOUS=1\nALLOWED=0\nRISK_LEVEL=high\nDECISION=manual-required\nREASON=multiple active autonomous sessions (%s) — pass --coordinator or --session\n' "$DISCOVERY_ACTIVE_LIST"
      exit 1
    fi
    _tmp=$(mktemp "${TMPDIR:-/tmp}/t3-auto-eval.XXXXXX") || die "cannot create temp file"
    trap 'rm -f "$_tmp"' EXIT
    read_json_input_to_file "$FILE_ARG" "$JSON_ARG" "$_tmp"
    if [ -z "$SESS_ARG$SCOPE_ARG" ] && load_standing_lib && standing_rules_exist; then
      standing_evaluate_risk "$_tmp"
    else
      run_auto_perl evaluate-risk "$RESOLVED_STATE_FILE" "$SESS_ARG" "$_tmp"
    fi
    ;;

  record-standing-decision)
    load_standing_lib || {
      printf 'ALLOWED=0\nDECISION=manual-required\nREASON=standing rules are not installed\n'
      exit 1
    }
    standing_record_decision
    ;;

  enable)
    discover_session_target "$COORD_ARG" "" "enable" "$GROUP_ARG" "$TARGET_REF_ARG"
    _transfers=0
    if [ -n "$RESOLVED_GROUP_ID" ] && [ -n "$GIT_COMMON_DIR" ] && [ -d "$GIT_COMMON_DIR/t3-project-groups-v1/groups" ]; then
      _gst=$(lookup_group_status_readonly "$GIT_COMMON_DIR" "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" transfers 2>/dev/null) || _gst=""
      case "$_gst" in
        "active "*) _transfers="${_gst#active }" ;;
        *) die "cannot enable autonomous mode for closed or replaced project group $RESOLVED_GROUP_ID" ;;
      esac
    fi
    # A --scope session belongs to no project. Every other enable holds this until the session file is published.
    if [ -z "$SCOPE_ARG" ]; then
      _pdir="$GIT_COMMON_DIR"
      [ -n "$_pdir" ] || _pdir=$(pwd -P)
      if [ "${T3_PROJECT_ENABLE_HELD:-}" != "$_pdir" ]; then
        with_project_enable_lock "$_pdir" "${ORIG_ARGS[@]}"
      fi
      project_enable_held "$_pdir" || die "project enable lock is not held (unset T3_PROJECT_ENABLE_HELD)"
    fi
    require_live_lead
    if [ "${T3_AUTO_LOCK_HELD:-0}" != "1" ]; then
      with_session_lock "$RESOLVED_LOCK_FILE" "${ORIG_ARGS[@]}"
    fi
    _iv="${INTERVAL_MS_ARG:-3600000}"
    _cid="$COORD_ARG"
    [ -n "$_cid" ] || _cid="$WORKTREE_COORD_HINT"
    run_auto_perl enable "$RESOLVED_STATE_FILE" "$PROJECT_KEY" "$GIT_COMMON_DIR" "$SCOPE_LABEL" \
      "$RESOLVED_COORD_KEY" "$_cid" "$COORD_LINK_ARG" "$TARGET_BRANCH_ARG" \
      "$ALLOW_MERGE_TARGETS_ARG" "$DISABLE_PR_MERGE_ARG" "$_iv" "$NOTE_ARG" "$(now_utc)" \
      "$RESOLVED_GROUP_ID" "$RESOLVED_TARGET_REF" "$_transfers"
    ;;

  bind-schedule)
    [ -n "$SESS_ARG" ] || die "bind-schedule requires --session ID"
    [ -n "$SCHED_TID_ARG" ] || die "bind-schedule requires --scheduled-task-id TID"
    discover_session_target "$COORD_ARG" "$SESS_ARG" "write-existing" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    [ -f "$RESOLVED_STATE_FILE" ] || die "autonomous mode is not active (no state file)"
    require_live_lead
    if [ "${T3_AUTO_LOCK_HELD:-0}" != "1" ]; then
      with_session_lock "$RESOLVED_LOCK_FILE" "${ORIG_ARGS[@]}"
    fi
    run_auto_perl bind-schedule "$RESOLVED_STATE_FILE" "$SESS_ARG" "$SCHED_TID_ARG" "$CRID_ARG" \
      "$INTERVAL_MS_ARG" "$NEXT_RUN_ARG" "$(now_utc)"
    ;;

  record-decision)
    [ -n "$SESS_ARG" ] || die "record-decision requires --session ID"
    discover_session_target "$COORD_ARG" "$SESS_ARG" "write-existing" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    [ -f "$RESOLVED_STATE_FILE" ] || die "autonomous mode is not active (no state file)"
    require_live_lead
    if [ "${T3_AUTO_LOCK_HELD:-0}" != "1" ]; then
      with_session_lock "$RESOLVED_LOCK_FILE" "${ORIG_ARGS[@]}"
    fi
    _tmp=$(mktemp "${TMPDIR:-/tmp}/t3-auto-dec.XXXXXX") || die "cannot create temp file"
    trap 'rm -f "$_tmp"' EXIT
    read_json_input_to_file "$FILE_ARG" "$JSON_ARG" "$_tmp"
    run_auto_perl record-decision "$RESOLVED_STATE_FILE" "$SESS_ARG" "$_tmp" "$(now_utc)"
    ;;

  queue-pending)
    [ -n "$SESS_ARG" ] || die "queue-pending requires --session ID"
    discover_session_target "$COORD_ARG" "$SESS_ARG" "write-existing" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    [ -f "$RESOLVED_STATE_FILE" ] || die "autonomous mode is not active (no state file)"
    require_live_lead
    if [ "${T3_AUTO_LOCK_HELD:-0}" != "1" ]; then
      with_session_lock "$RESOLVED_LOCK_FILE" "${ORIG_ARGS[@]}"
    fi
    _tmp=$(mktemp "${TMPDIR:-/tmp}/t3-auto-pend.XXXXXX") || die "cannot create temp file"
    trap 'rm -f "$_tmp"' EXIT
    read_json_input_to_file "$FILE_ARG" "$JSON_ARG" "$_tmp"
    run_auto_perl queue-pending "$RESOLVED_STATE_FILE" "$SESS_ARG" "$_tmp" "$(now_utc)" || exit $?
    print_patrol_pointer queue-pending
    ;;

  record-patrol)
    [ -n "$SESS_ARG" ] || die "record-patrol requires --session ID"
    discover_session_target "$COORD_ARG" "$SESS_ARG" "write-existing" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    [ -f "$RESOLVED_STATE_FILE" ] || die "autonomous mode is not active (no state file)"
    require_live_lead
    if [ "${T3_AUTO_LOCK_HELD:-0}" != "1" ]; then
      with_session_lock "$RESOLVED_LOCK_FILE" "${ORIG_ARGS[@]}"
    fi
    _tmp=$(mktemp "${TMPDIR:-/tmp}/t3-auto-pat.XXXXXX") || die "cannot create temp file"
    trap 'rm -f "$_tmp"' EXIT
    read_json_input_to_file "$FILE_ARG" "$JSON_ARG" "$_tmp"
    run_auto_perl record-patrol "$RESOLVED_STATE_FILE" "$SESS_ARG" "$_tmp" "$(now_utc)" || exit $?
    print_patrol_pointer record-patrol
    ;;

  disable)
    discover_session_target "$COORD_ARG" "$SESS_ARG" "write-existing" "$GROUP_ARG" "$TARGET_REF_ARG"
    if [ "$DISCOVERY_AMBIGUOUS" -eq 1 ]; then
      die "multiple active sessions ($DISCOVERY_ACTIVE_LIST) — specify --coordinator or --session"
    fi
    require_live_lead
    if [ ! -f "$RESOLVED_STATE_FILE" ]; then
      printf 'IDEMPOTENT_NOOP=1\nACTIVE=0\nLAST_SESSION_ID=\n'
      exit 0
    fi
    if [ "${T3_AUTO_LOCK_HELD:-0}" != "1" ]; then
      with_session_lock "$RESOLVED_LOCK_FILE" "${ORIG_ARGS[@]}"
    fi
    _ttmp=""
    if [ -n "$THREADS_FILE_ARG" ] || [ -n "$THREADS_JSON_ARG" ]; then
      _ttmp=$(mktemp "${TMPDIR:-/tmp}/t3-auto-thr.XXXXXX") || die "cannot create temp file"
      trap 'rm -f "$_ttmp"' EXIT
      read_json_input_to_file "$THREADS_FILE_ARG" "$THREADS_JSON_ARG" "$_ttmp"
    fi
    _dis_out=$(run_auto_perl disable "$RESOLVED_STATE_FILE" "$ARCHIVE_DIR" "$REPORTS_DIR" "$SESS_ARG" \
      "$CLEANUP_STATUS_ARG" "$CLEANUP_NOTE_ARG" "$_ttmp" "$(now_utc)")
    _dis_rc=$?
    [ -z "$_dis_out" ] || printf '%s\n' "$_dis_out"
    [ "$_dis_rc" -ne 0 ] || write_offline_page "$_dis_out"
    exit "$_dis_rc"
    ;;

  panel)
    [ "$T3_PREVIEW_ARG" -eq 1 ] || die "panel requires --t3-preview"
    [ "$RULES_ONLY_ARG" -eq 0 ] || [ -z "$SESS_ARG" ] || die "pass either --session or --rules-only, not both"
    # The panel finds its session itself: unlike status, it also looks at grouped sessions and lists several active ones.
    set -- --repo="$(pwd -P)" --scope="$SCOPE_ARG" --group="$GROUP_ARG" --target-ref="$TARGET_REF_ARG" \
      --coordinator="$COORD_ARG" --t3-preview
    [ -z "$SESS_ARG" ] || set -- "$@" --session "$SESS_ARG"
    [ "$RULES_ONLY_ARG" -eq 0 ] || set -- "$@" --rules-only
    exec python3 -I -B "$(dirname "$(self_path)")/t3-autonomous-panel.py" open "$@"
    ;;

  *)
    die "unknown subcommand: $CMD"
    ;;
esac
