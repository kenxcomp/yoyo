#!/usr/bin/env bash
# t3-workflow-state.sh — worktree-private persistent state & ownership manifest manager for t3-workflow (v1.3.0).
#
# Stores state outside the working tree at:
#   $(git rev-parse --git-dir)/t3-workflow-state.json
# so linked worktrees are isolated, git status / t3-cr-state.sh tree-clean stay clean,
# and Stage 1 -> Stage 2 -> Stage 3 (freshContext: true) -> /t3-task-cleanup recover full state losslessly.
#
# Subcommands:
#   path                                                        (read-only: print STATE_FILE & EXISTS)
#   show [--section NAME] [--summary] [--allow-branch-mismatch] (read-only: print state JSON or summary)
#   init [--file JSON] [--force]                                (create state from JSON file or stdin)
#   patch (--file JSON | --json STR)                            (merge partial updates; planCalibration managed via record-calibration)
#   upsert-delegate (--json STR | --file JSON)                  (merge/update ownership.allDelegates[], preserving identity)
#   upsert-replay (--json STR | --file JSON)                    (add/update ownership.replaySlots[])
#   upsert-simulator (--json STR | --file JSON)                 (add/update ownership.simulators[] keyed by hostId+udid)
#   upsert-build-output (--json STR | --file JSON) [--reopen | --if-absent] [--expect-created-at TIME --expect-build-root-id ID|none]
#                                                               (add/merge ownership.buildOutputs[] by resolved path, in every
#                                                                row of that path. --if-absent: add only. --expect-*: only to the
#                                                                expected state, required with --if-absent)
#   ensure-build-root-id --expect-created-at TIME --expect-build-root-id ID|none
#                                                               (give a state of an older version its buildRootId)
#   compute-red-tree (--paths P1,P2 | --paths-file F | --paths-null-file F) [--rev REF]
#                                                               (read-only: exact-byte literal-pathspec HEAD blob hash)
#   record-calibration (--file JSON | --json STR) [--allow-dirty]
#                                                               (record Implementation-vs-Plan calibration)
#   update-test-gate (--file JSON | --json STR) --expected-revision N
#                                                               (atomically update validated testGate section with monotonic CAS)
#   increment-test-blocked                                      (atomically increment testGate.blockedCount under lock)
#   update-visual-gate --op OP --gate-id ID --expected-revision N (--file JSON | --json STR)
#                                                               (written only by t3-visual-gate.py, see references/visual-gate.md)
#   check-stage-ready --for (stage2|stage3|cleanup)             (read-only: single-snapshot preflight gate; 0=ready, 1=not ready, 2=error)
#   reset --confirm [--force]                                   (archive/remove state file)
#
# T3_WF_LOCK_WAIT_MS=N limits the wait for the state lock. After that, the exit code is 75.
#
# Compatible with macOS bash 3.2 + Perl core JSON::PP.

set -u

SELF_VERSION="1.3.0"
die() { printf 't3-workflow-state: %s\n' "$*" >&2; exit 2; }
now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

self_path() {
  _sp_d=$(cd "$(dirname "$0")" && pwd -P)
  printf '%s/%s\n' "$_sp_d" "$(basename "$0")"
}

resolve_git_path_abs() {
  _rgp_rel="$1"
  _rgp_gdir=$(git rev-parse --git-dir 2>/dev/null) || return 1
  case "$_rgp_gdir" in
    /*) ;;
    *) _rgp_gdir="$(pwd -P)/$_rgp_gdir" ;;
  esac
  [ -d "$_rgp_gdir" ] || return 1
  _rgp_cdir=$(cd "$_rgp_gdir" && pwd -P) || return 1
  printf '%s/%s\n' "$_rgp_cdir" "$_rgp_rel"
}

resolve_paths() {
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not inside a git work tree"
  WORKTREE_ROOT=$(cd "$(git rev-parse --show-toplevel)" && pwd -P) || die "cannot resolve worktree root"
  _cg=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _cg=""
  if [ -z "$_cg" ]; then
    _cg=$(git rev-parse --git-common-dir 2>/dev/null) || die "cannot resolve git common dir"
    case "$_cg" in /*) ;; *) _cg="$(pwd -P)/$_cg" ;; esac
  fi
  GIT_COMMON_DIR=$(cd "$_cg" && pwd -P) || die "cannot resolve canonical git common dir"
  BRANCH=$(git branch --show-current 2>/dev/null || true)
  STATE_FILE=$(resolve_git_path_abs "t3-workflow-state.json") || die "cannot resolve git-dir t3-workflow-state.json"
  LOCK_FILE=$(resolve_git_path_abs "t3-workflow-state.lock") || die "cannot resolve git-dir t3-workflow-state.lock"
}

require_attached_branch() {
  [ -n "$BRANCH" ] || die "detached HEAD — check out a task branch first"
}

check_target_safe() {
  _cts="$1"
  [ ! -L "$_cts" ] || die "refusing symlink target: $_cts"
  [ ! -d "$_cts" ] || die "refusing directory target: $_cts"
}

with_state_lock() {
  resolve_paths
  check_target_safe "$LOCK_FILE"
  exec perl -MFcntl=:flock,O_RDWR,O_CREAT,F_SETFD -MPOSIX=dup2 -MTime::HiRes=time,sleep -e '
    my $lf = shift @ARGV;
    my $o_nofollow = eval { Fcntl::O_NOFOLLOW() } || 0;
    if (-l $lf || -d $lf) { print STDERR "t3-workflow-state: refusing symlink/directory lockfile $lf\n"; exit 2; }
    sysopen(my $l, $lf, O_RDWR | O_CREAT | $o_nofollow, 0600)
      or do { print STDERR "t3-workflow-state: cannot open lock $lf: $!\n"; exit 2 };
    if (!-f $l) { close $l; print STDERR "t3-workflow-state: lockfile is not a regular file: $lf\n"; exit 2; }
    my $wait = $ENV{T3_WF_LOCK_WAIT_MS};
    if (defined $wait && length $wait) {
      if ($wait !~ /\A[0-9]{1,9}\z/) { print STDERR "t3-workflow-state: invalid T3_WF_LOCK_WAIT_MS\n"; exit 2; }
      my $deadline = time() + $wait / 1000;
      until (flock($l, LOCK_EX | LOCK_NB)) {
        if (!$!{EWOULDBLOCK} && !$!{EINTR}) { print STDERR "t3-workflow-state: flock failed on $lf: $!\n"; exit 2; }
        if (time() >= $deadline) { print STDERR "t3-workflow-state: the state lock is busy\n"; exit 75; }
        sleep(0.02);
      }
    }
    flock($l, LOCK_EX) or do { print STDERR "t3-workflow-state: flock failed on $lf: $!\n"; exit 2 };
    if (fileno($l) != 9) { defined POSIX::dup2(fileno($l), 9) or do { print STDERR "t3-workflow-state: dup2: $!\n"; exit 2 } }
    open(my $nine, "+<&=", 9) or do { print STDERR "t3-workflow-state: fd 9: $!\n"; exit 2 };
    defined fcntl($nine, F_SETFD, 0) or do { print STDERR "t3-workflow-state: fcntl(F_SETFD): $!\n"; exit 2 };
    $ENV{T3_WF_LOCK_HELD} = 1;
    exec @ARGV or do { print STDERR "t3-workflow-state: exec: $!\n"; exit 2 };
  ' -- "$LOCK_FILE" bash "$(self_path)" "$@"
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

# Reusable strict typed-JSON + schema + atomic-commit Perl engine.
# Exits 0 on success, 1 on check-ready READY=0, 2 on ANY validation/IO/identity error.
run_state_perl() {
  perl -MCwd=abs_path -MJSON::PP -MEncode -MDigest::SHA=sha256_hex -MFcntl=O_RDONLY,O_WRONLY,O_CREAT,O_EXCL -MFile::Basename=dirname -e '
    use strict; use warnings;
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
      print STDERR Encode::encode("UTF-8", "t3-workflow-state: $msg\n");
      exit 2;
    }

    # Strict typed JSON parser: preserves exact JSON types (str vs num vs bool vs null vs arr vs obj)
    # and rejects duplicate keys and invalid UTF-8!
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
        fail2("integer out of safe 64-bit range: '\''$raw'\''")
          if $raw =~ /\A-?[0-9]{19,}\z/;
        return int($raw);
      }
      return $n->[1] ? JSON::PP::true : JSON::PP::false if $t eq "bool";
      return undef if $t eq "null";
      return [ map { $ast_to_plain->($_) } @{$n->[1]} ] if $t eq "arr";
      return { map { $_ => $ast_to_plain->($n->[1]{$_}) } keys %{$n->[1]} } if $t eq "obj";
      fail2("internal AST node error");
    };

    my $read_raw_file = sub {
      my ($f, $label) = @_;
      fail2("refusing symlink $f") if -l $f;
      sysopen(my $fh, $f, O_RDONLY | $O_NOFOLLOW) or fail2("cannot open $label ($f): $!");
      if (!-f $fh) { close $fh; fail2("$label is not a regular file: $f"); }
      binmode($fh, ":raw");
      local $/; my $raw = <$fh>;
      close $fh or fail2("cannot close $label ($f): $!");
      return defined $raw ? $raw : "";
    };
    my $read_typed_file = sub { $parse_typed_json->($read_raw_file->(@_), $_[1]) };

    my $commit_bytes_atomically = sub {
      my ($dst, $bytes) = @_;
      fail2("refusing symlink/directory target $dst") if -l $dst || -d $dst;
      my $dir = dirname($dst);
      my ($tmp, $oh);
      for (1 .. 32) {
        my $rnd = sprintf("%08x%08x", int(rand(0xFFFFFFFF)), int(rand(0xFFFFFFFF)));
        my $cand = "$dir/.t3-workflow-state.$$.$rnd.tmp";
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
    my $commit_ast_atomically = sub { $commit_bytes_atomically->($_[0], $J->encode($ast_to_plain->($_[1]))) };

    my %VALID_STAGE = map { $_ => 1 } qw(stage1-planning stage2-implementing stage2-calibrated stage3-cr-pr completed cleaned-up);
    my %VALID_TIER  = map { $_ => 1 } qw(tdd single-track small-direct);
    my %VALID_HEAD_STATUS = map { $_ => 1 } qw(unset valid remapped invalidated);
    my %VALID_VERIFIED_STAGE = map { $_ => 1 } qw(unset contract red-merged red-verified blue-merged green-verified calibrated cr-converged published);
    my %VALID_CAL_STATUS = map { $_ => 1 } qw(pending passed passed-with-notes blocked-replan-required);
    my %VALID_PUB_STATUS = map { $_ => 1 } qw(unset published publish-held local-only);
    my %VALID_TERM = map { $_ => 1 } qw(active completed failed cancelled interrupted);
    my %VALID_DISP = map { $_ => 1 } qw(active integrated ported approved-discard retain cleaned);
    my %VALID_REPLAY_DISP = map { $_ => 1 } qw(active replay-evidence-saved cleaned retain);
    my %VALID_SIM_ORIGIN = map { $_ => 1 } qw(session-created pre-existing);
    my %VALID_SIM_DISP = map { $_ => 1 } qw(active closed deleted retained);
    my %VALID_BO_KIND = map { $_ => 1 } qw(derived-data test-output other);
    my %VALID_BO_DISP = map { $_ => 1 } qw(active cleaned retained);
    my %VALID_BO_CLASS = map { $_ => 1 } qw(cache evidence);
    my @BO_OPTIONAL = qw(class platform role source);
    my %VALID_TG_SCOPE   = map { $_ => 1 } qw(focused-only final-gate);
    my %VALID_TG_PURPOSE = map { $_ => 1 } qw(stage3-final stage2-final direct-final standard-final override);
    my %VALID_TG_TIER    = map { $_ => 1 } qw(task-full repo-wide);
    my %VALID_TG_RUN_TIER = map { $_ => 1 } qw(focused task-full repo-wide non-test);
    my %VALID_TG_CAUSE   = map { $_ => 1 } qw(focused-scope-gap cross-module-regression red-spec-mismatch flaky-or-env stale-fixture-or-state invocation-error);
    my %VALID_TG_SPAWN   = map { $_ => 1 } qw(exec-not-found exec-permission exec-os-error);
    my %CODE_DEFECT_CAUSE = map { $_ => 1 } qw(focused-scope-gap cross-module-regression red-spec-mismatch);

    my $req_str = sub {
      my ($n, $w) = @_;
      fail2("$w must be a JSON string") unless defined($n) && $n->[0] eq "str";
      return $n->[1];
    };
    my $req_nonempty_str = sub {
      my ($n, $w) = @_;
      my $s = $req_str->($n, $w);
      fail2("$w must be non-empty string") unless length($s);
      return $s;
    };
    my $req_bool = sub {
      my ($n, $w) = @_;
      fail2("$w must be a JSON boolean") unless defined($n) && $n->[0] eq "bool";
      return $n->[1];
    };
    my $req_pos_int = sub {
      my ($n, $w) = @_;
      fail2("$w must be a positive integer") unless defined($n) && $n->[0] eq "num";
      my $raw = $n->[1];
      fail2("$w must be a positive integer (got '\''$raw'\'')")
        unless $raw =~ /\A([0-9]+)(?:\.([0-9]+))?(?:[eE]([+-]?[0-9]+))?\z/;
      my ($ip, $fp, $ex_str) = ($1, defined($2) ? $2 : "", defined($3) ? $3 : "0");
      my $digits = $ip . $fp;
      $digits =~ s/\A0+//;
      fail2("$w must be >= 1 (got '\''$raw'\'')") unless length($digits);
      my $tz = 0;
      if ($digits =~ s/(0+)\z//) { $tz = length($1); }
      my $ex_sign = ($ex_str =~ s/\A([+-])//) ? $1 : "+";
      $ex_str =~ s/\A0+//;
      $ex_str = "0" unless length($ex_str);
      fail2("$w exponent out of range (got '\''$raw'\'')") if length($ex_str) > 9;
      my $ex_val = ($ex_sign eq "-") ? -int($ex_str) : int($ex_str);
      my $shift = $ex_val - length($fp) + $tz;
      fail2("$w must be an exact integer (got '\''$raw'\'')") if $shift < 0;
      fail2("$w out of safe integer range (got '\''$raw'\'')") if length($digits) + $shift > 16;
      my $int_str = $digits . ("0" x $shift);
      fail2("$w out of safe 64-bit integer range (got '\''$raw'\'')")
        if length($int_str) == 16 && $int_str gt "9007199254740991";
      $n->[1] = $int_str;
      return int($int_str);
    };
    my $req_nonneg_int = sub {
      my ($n, $w) = @_;
      fail2("$w must be a non-negative integer") unless defined($n) && $n->[0] eq "num";
      my $raw = $n->[1];
      fail2("$w must be a non-negative integer (got '\''$raw'\'')")
        unless $raw =~ /\A([0-9]+)\z/;
      fail2("$w out of safe integer range (got '\''$raw'\'')") if length($raw) > 16;
      return int($raw);
    };
    # The exact range of the schema: 0..2**53-1. Sixteen digits compare as text, so no number is rounded first.
    my $req_safe_nonneg_int = sub {
      my ($n, $w) = @_;
      $req_nonneg_int->($n, $w);
      my $raw = $n->[1];
      fail2("$w out of safe integer range (got '\''$raw'\'')") if length($raw) == 16 && $raw gt "9007199254740991";
      return int($raw);
    };
    my $req_safe_pos_int = sub {
      my ($n, $w) = @_;
      my $v = $req_safe_nonneg_int->($n, $w);
      fail2("$w must be >= 1 (got '\''$v'\'')") if $v < 1;
      return $v;
    };
    my $req_sha = sub {
      my ($n, $w) = @_;
      my $s = $req_str->($n, $w);
      fail2("$w must be a 40-64 hex commit SHA (got '\''$s'\'')")
        unless $s =~ /\A[0-9a-f]{40,64}\z/;
      return $s;
    };
    my $req_str_arr = sub {
      my ($n, $w) = @_;
      fail2("$w must be an array of strings") unless defined($n) && $n->[0] eq "arr";
      my @out;
      for my $i (0 .. $#{$n->[1]}) { push @out, $req_str->($n->[1][$i], "${w}[$i]"); }
      return \@out;
    };
    my $req_sha_or_empty = sub {
      my ($n, $w) = @_;
      my $s = $req_str->($n, $w);
      fail2("$w must be empty or 40-64 hex commit SHA (got '\''$s'\'')")
        if length($s) && $s !~ /\A[0-9a-f]{40,64}\z/;
      return $s;
    };
    my $req_obj_keys = sub {
      my ($n, $w, $req_list, $opt_list) = @_;
      fail2("$w must be a JSON object") unless defined($n) && $n->[0] eq "obj";
      my $h = $n->[1];
      my %allowed = map { $_ => 1 } (@$req_list, @{$opt_list || []});
      for my $k (@$req_list) { fail2("$w.$k is required") unless exists $h->{$k}; }
      for my $k (keys %$h) { fail2("unknown key $w.$k") unless $allowed{$k}; }
      return $h;
    };

    my $S = sub { ["str", $_[0]] };
    my $B = sub { ["bool", $_[0] ? 1 : 0] };
    my $N = sub { ["num", "$_[0]"] };
    my $A = sub { ["arr", $_[0] || []] };
    my $O = sub { ["obj", $_[0] || {}] };
    my $NULL = sub { ["null", undef] };

    my $default_test_gate_ast = sub {
      return $O->({
        scope                   => $S->("focused-only"),
        revision                => $N->(0),
        lease                   => $NULL->(),
        activeRun               => $NULL->(),
        verifiedFullRuns        => $A->([]),
        pendingFailureDiagnosis => $NULL->(),
        failureHistory          => $A->([]),
        overrides               => $A->([]),
        blockedCount            => $N->(0),
      });
    };

    my $default_cal_ast = sub {
      return $O->({
        status             => $S->("pending"),
        taskDir            => $S->(""),
        planDocRef         => $S->(""),
        planCommitSha      => $S->(""),
        implementedSha     => $S->(""),
        calibratedAt       => $S->(""),
        changedFiles       => $A->([]),
        keyContracts       => $A->([]),
        testCommand        => $S->(""),
        expectedTestIds    => $A->([]),
        verifiedTests      => $A->([]),
        redToGreenEvidence => $S->(""),
        alignmentSummary   => $S->(""),
        minorAdjustments   => $A->([]),
        crFocusNotes       => $A->([]),
      });
    };

    my $default_state_ast = sub {
      my ($wt, $common, $branch, $now) = @_;
      return $O->({
        schemaVersion => $N->(1),
        worktreeRoot  => $S->($wt),
        gitCommonDir  => $S->($common),
        taskBranch    => $S->($branch),
        stage         => $S->("stage1-planning"),
        createdAt     => $S->($now),
        updatedAt     => $S->($now),
        taskMeta => $O->({
          taskTitle                => $S->(""),
          targetBranch             => $S->(""),
          baseRef                  => $S->(""),
          expectedBaseSha          => $S->(""),
          planCommitSha            => $S->(""),
          taskDir                  => $S->(""),
          planDocRef               => $S->(""),
          hasTrellis               => $B->(0),
          workflowTier             => $S->("tdd"),
          tddExemptReason          => $S->(""),
          implementationAuthorized => $B->(0),
          publishAuthorized        => $B->(0),
          coordinatorThreadId      => $S->(""),
          taskThreadId             => $S->(""),
          uiMockupRef              => $S->(""),
          uiConstraints            => $S->(""),
          testCommand              => $S->(""),
          expectedTestIds          => $A->([]),
          completionEvidence       => $A->([]),
          modelConfig              => $O->({}),
        }),
        mergeState => $O->({
          contractSha        => $S->(""),
          preMergeHead       => $S->(""),
          postRedHead        => $S->(""),
          postBlueHead       => $S->(""),
          postRedHeadStatus  => $S->("unset"),
          postBlueHeadStatus => $S->("unset"),
          lastVerifiedStage  => $S->("unset"),
          lastRedInputTree   => $S->(""),
          lastRedInputPaths  => $A->([]),
          activeMergeIntent  => $NULL->(),
        }),
        planCalibration => $default_cal_ast->(),
        crState => $O->({
          reviewedBaseSha  => $S->(""),
          lastReviewedHead => $S->(""),
          verifiedSha      => $S->(""),
          prUrl            => $S->(""),
          publishStatus    => $S->("unset"),
        }),
        ownership => $O->({
          allDelegates => $A->([]),
          replaySlots  => $A->([]),
          simulators   => $A->([]),
          buildOutputs => $A->([]),
        }),
        testGate => $default_test_gate_ast->(),
      });
    };

    my $validate_delegate_ast = sub {
      my ($n, $w) = @_;
      my $h = $req_obj_keys->($n, $w, [qw(role step generation clientRequestId taskId childThreadId link hasWorktree canonicalWorktreePath branch headSha terminalState disposition)]);
      $req_nonempty_str->($h->{role}, "$w.role");
      $req_nonempty_str->($h->{step}, "$w.step");
      $req_pos_int->($h->{generation}, "$w.generation");
      my $crid = $req_str->($h->{clientRequestId}, "$w.clientRequestId");
      my $tid  = $req_str->($h->{taskId}, "$w.taskId");
      fail2("$w requires non-empty taskId or clientRequestId") unless length($tid) || length($crid);
      $req_str->($h->{childThreadId}, "$w.childThreadId");
      $req_str->($h->{link}, "$w.link");
      $req_bool->($h->{hasWorktree}, "$w.hasWorktree");
      $req_str->($h->{canonicalWorktreePath}, "$w.canonicalWorktreePath");
      $req_str->($h->{branch}, "$w.branch");
      $req_sha_or_empty->($h->{headSha}, "$w.headSha");
      my $ts = $req_str->($h->{terminalState}, "$w.terminalState");
      fail2("invalid $w.terminalState '\''$ts'\''") unless $VALID_TERM{$ts};
      my $dp = $req_str->($h->{disposition}, "$w.disposition");
      fail2("invalid $w.disposition '\''$dp'\''") unless $VALID_DISP{$dp};
    };

    my $validate_replay_ast = sub {
      my ($n, $w) = @_;
      my $h = $req_obj_keys->($n, $w, [qw(owner canonicalWorktreePath branch headSha disposition)]);
      my $ow = $req_str->($h->{owner}, "$w.owner");
      fail2("$w.owner must be host-helper") unless $ow eq "host-helper";
      $req_nonempty_str->($h->{canonicalWorktreePath}, "$w.canonicalWorktreePath");
      $req_str->($h->{branch}, "$w.branch");
      $req_sha_or_empty->($h->{headSha}, "$w.headSha");
      my $dp = $req_str->($h->{disposition}, "$w.disposition");
      fail2("invalid $w.disposition '\''$dp'\''") unless $VALID_REPLAY_DISP{$dp};
    };

    my $validate_sim_ast = sub {
      my ($n, $w) = @_;
      my $h = $req_obj_keys->($n, $w, [qw(udid hostId origin openedInDevicePanel disposition)]);
      $req_nonempty_str->($h->{udid}, "$w.udid");
      $req_nonempty_str->($h->{hostId}, "$w.hostId");
      my $or = $req_str->($h->{origin}, "$w.origin");
      fail2("invalid $w.origin '\''$or'\''") unless $VALID_SIM_ORIGIN{$or};
      $req_bool->($h->{openedInDevicePanel}, "$w.openedInDevicePanel");
      my $dp = $req_str->($h->{disposition}, "$w.disposition");
      fail2("invalid $w.disposition '\''$dp'\''") unless $VALID_SIM_DISP{$dp};
    };

    my $validate_bo_ast = sub {
      my ($n, $w) = @_;
      my $h = $req_obj_keys->($n, $w, [qw(path kind disposition)], \@BO_OPTIONAL);
      $req_nonempty_str->($h->{path}, "$w.path");
      my $kd = $req_str->($h->{kind}, "$w.kind");
      fail2("invalid $w.kind '\''$kd'\''") unless $VALID_BO_KIND{$kd};
      my $dp = $req_str->($h->{disposition}, "$w.disposition");
      fail2("invalid $w.disposition '\''$dp'\''") unless $VALID_BO_DISP{$dp};
      if (exists $h->{class}) {
        my $cl = $req_str->($h->{class}, "$w.class");
        fail2("invalid $w.class '\''$cl'\''") unless $VALID_BO_CLASS{$cl};
      }
      fail2("$w.platform and $w.role must be given together") if exists $h->{platform} != exists $h->{role};
      for my $k (grep { exists $h->{$_} } qw(platform role)) {
        my $slug = $req_str->($h->{$k}, "$w.$k");
        fail2("invalid $w.$k '\''$slug'\''") unless $slug =~ /\A[a-z0-9][a-z0-9-]{0,47}\z/;
      }
      if (exists $h->{source}) {
        my $sr = $req_str->($h->{source}, "$w.source");
        fail2("invalid $w.source '\''$sr'\''") unless $sr eq "hook";
      }
    };

    my $TG_CANCEL_REASON = qr/(?:newer-state|decision-required|operator-abort)/;
    my $req_evidence_kind = sub {
      my ($rec, $w) = @_;
      return unless exists $rec->{evidenceKind};
      my $k = $req_str->($rec->{evidenceKind}, "$w.evidenceKind");
      fail2("invalid $w.evidenceKind '\''$k'\''") unless $k =~ /\A(?:build|verification)\z/;
    };

    # A word of a closed list, as in an enum of the schema.
    my $req_word = sub {
      my ($n, $w, @words) = @_;
      my $s = $req_str->($n, $w);
      fail2("invalid $w '\''$s'\''") unless grep { $_ eq $s } @words;
      return $s;
    };
    my @TG_TIMEOUT_STATUS = qw(stalled timed_out);
    my @TG_ACTIVITY = qw(running lock-wait);
    my @TG_GROUP_OUTCOME = qw(terminated killed ended);
    # The type of each key that watch, termination, timeout and timedOutRuns share follows from its name.
    my $req_timeout_fields = sub {
      my ($h, $w) = @_;
      for my $k (grep { exists $h->{$_} } qw(quietTimeoutSeconds wallTimeoutSeconds)) {
        fail2("$w.$k must be 0..86400") if $req_safe_nonneg_int->($h->{$k}, "$w.$k") > 86400;
      }
      $req_word->($h->{$_}, "$w.$_", qw(cli env user-project repository user-default default))
        for grep { exists $h->{$_} } qw(quietSource wallSource);
      $req_word->($h->{$_}, "$w.$_", @TG_ACTIVITY) for grep { exists $h->{$_} } qw(activity activityAtTrigger);
      $req_word->($h->{$_}, "$w.$_", @TG_TIMEOUT_STATUS) for grep { exists $h->{$_} } qw(status timeoutStatus);
      $req_word->($h->{groupOutcome}, "$w.groupOutcome", @TG_GROUP_OUTCOME) if exists $h->{groupOutcome};
      $req_bool->($h->{$_}, "$w.$_") for grep { exists $h->{$_} } qw(progressAfterLastLockWait planningBaseline);
      $req_safe_nonneg_int->($h->{$_}, "$w.$_")
        for grep { exists $h->{$_} } qw(elapsedMs quietMs lockWaitProtectedMs lockWaitedSeconds holderStalledCount);
      $req_safe_pos_int->($h->{lastHolderStalledPid}, "$w.lastHolderStalledPid") if exists $h->{lastHolderStalledPid};
      $req_nonempty_str->($h->{$_}, "$w.$_")
        for grep { exists $h->{$_} } qw(triggeredAt endedAt executionStartedAt lastOutputAt lastProgressAt lastLockWaitAt
                                        lockWaitExpiresAt lastHolderStalledAt);
    };
    my $req_watch = sub {
      my ($ar, $w) = @_;
      my $wt = $req_obj_keys->($ar->{watch}, $w,
        [qw(quietTimeoutSeconds wallTimeoutSeconds quietSource wallSource activity lockWaitProtectedMs progressAfterLastLockWait)],
        [qw(executionStartedAt lastOutputAt lastProgressAt lastLockWaitAt lockWaitExpiresAt lockWaitedSeconds
            lastHolderStalledAt holderStalledCount lastHolderStalledPid termination)]);
      $req_timeout_fields->($wt, $w);
      return unless exists $wt->{termination};
      my $tw = "$w.termination";
      my $tm = $req_obj_keys->($wt->{termination}, $tw,
        [qw(status triggeredAt elapsedMs quietMs lockWaitProtectedMs activityAtTrigger progressAfterLastLockWait phase
            evidenceKind planningBaseline members)]);
      $req_timeout_fields->($tm, $tw);
      $req_word->($tm->{phase}, "$tw.phase", qw(terminating incomplete));
      $req_evidence_kind->($tm, $tw);
      fail2("$tw.members must be an array (<=64)") unless $tm->{members}[0] eq "arr" && @{$tm->{members}[1]} <= 64;
      for my $i (0 .. $#{$tm->{members}[1]}) {
        my $mb = $req_obj_keys->($tm->{members}[1][$i], "$tw.members[$i]", [qw(pid start)]);
        $req_safe_pos_int->($mb->{pid}, "$tw.members[$i].pid");
        $req_nonempty_str->($mb->{start}, "$tw.members[$i].start");
      }
    };
    # The optional timeout of a diagnosis.
    my $req_timeout = sub {
      my ($rec, $w) = @_;
      $req_word->($rec->{timeoutStatus}, "$w.timeoutStatus", @TG_TIMEOUT_STATUS) if exists $rec->{timeoutStatus};
      return unless exists $rec->{timeout};
      my $to = $req_obj_keys->($rec->{timeout}, "$w.timeout",
        [qw(quietTimeoutSeconds wallTimeoutSeconds quietSource wallSource triggeredAt elapsedMs quietMs lockWaitProtectedMs
            activityAtTrigger progressAfterLastLockWait groupOutcome)],
        [qw(lastLockWaitAt lockWaitedSeconds lastHolderStalledAt holderStalledCount lastHolderStalledPid)]);
      $req_timeout_fields->($to, "$w.timeout");
    };

    my $validate_test_gate_ast = sub {
      my ($n, $w) = @_;
      fail2("$w must be a JSON object") unless defined($n) && $n->[0] eq "obj";
      my $h = $n->[1];
      my @req_k = qw(scope lease verifiedFullRuns pendingFailureDiagnosis failureHistory overrides blockedCount);
      my %allowed = map { $_ => 1 } (@req_k, qw(activeRun revision buildRuns cancelledRuns timedOutRuns pause));
      for my $k (@req_k) { fail2("$w.$k is required") unless exists $h->{$k}; }
      for my $k (keys %$h) { fail2("unknown key $w.$k") unless $allowed{$k}; }
      $h->{activeRun} = $NULL->() unless exists $h->{activeRun};
      $h->{revision} = $N->(0) unless exists $h->{revision};
      $req_nonneg_int->($h->{revision}, "$w.revision");
      my $sc = $req_str->($h->{scope}, "$w.scope");
      fail2("invalid $w.scope '\''$sc'\''") unless $VALID_TG_SCOPE{$sc};
      if ($h->{lease}[0] ne "null") {
        my $ls = $req_obj_keys->($h->{lease}, "$w.lease", [qw(headSha purpose allowRepoWide remainingRuns reason issuedAt expiresAt)], [qw(issuedRevision)]);
        $req_sha->($ls->{headSha}, "$w.lease.headSha");
        my $pur = $req_str->($ls->{purpose}, "$w.lease.purpose");
        fail2("invalid $w.lease.purpose '\''$pur'\''") unless $VALID_TG_PURPOSE{$pur};
        $req_bool->($ls->{allowRepoWide}, "$w.lease.allowRepoWide");
        $req_pos_int->($ls->{remainingRuns}, "$w.lease.remainingRuns");
        $req_nonempty_str->($ls->{reason}, "$w.lease.reason");
        $req_nonempty_str->($ls->{issuedAt}, "$w.lease.issuedAt");
        $req_str->($ls->{expiresAt}, "$w.lease.expiresAt");
        $req_nonneg_int->($ls->{issuedRevision}, "$w.lease.issuedRevision") if exists $ls->{issuedRevision};
      }
      if ($h->{activeRun}[0] ne "null") {
        fail2("$w.activeRun must be an object or null") unless $h->{activeRun}[0] eq "obj";
        my $ar = $h->{activeRun}[1];
        # Pre-upgrade migration: backfill pid/pgid/suiteKey on legacy activeRun objects so abort-run can clear them cleanly.
        $ar->{pid} = $N->(0) unless exists $ar->{pid};
        $ar->{pgid} = $N->(0) unless exists $ar->{pgid};
        $ar->{suiteKey} = $ar->{commandHash} if !exists $ar->{suiteKey} && exists $ar->{commandHash};
        $req_obj_keys->($h->{activeRun}, "$w.activeRun", [qw(runId pid pgid headSha treeHash tier suiteKey commandHash commandSummary startedAt)],
          [qw(issuedRevision runnerStart groupStart cancel watch)]);
        $req_nonempty_str->($ar->{runId}, "$w.activeRun.runId");
        $req_nonneg_int->($ar->{pid}, "$w.activeRun.pid");
        $req_nonneg_int->($ar->{pgid}, "$w.activeRun.pgid");
        $req_sha->($ar->{headSha}, "$w.activeRun.headSha");
        $req_sha->($ar->{treeHash}, "$w.activeRun.treeHash");
        my $rt = $req_str->($ar->{tier}, "$w.activeRun.tier");
        fail2("invalid $w.activeRun.tier '\''$rt'\''") unless $VALID_TG_RUN_TIER{$rt};
        $req_nonempty_str->($ar->{suiteKey}, "$w.activeRun.suiteKey");
        $req_nonempty_str->($ar->{commandHash}, "$w.activeRun.commandHash");
        $req_str->($ar->{commandSummary}, "$w.activeRun.commandSummary");
        $req_nonempty_str->($ar->{startedAt}, "$w.activeRun.startedAt");
        $req_nonneg_int->($ar->{issuedRevision}, "$w.activeRun.issuedRevision") if exists $ar->{issuedRevision};
        for my $k (qw(runnerStart groupStart)) { $req_nonempty_str->($ar->{$k}, "$w.activeRun.$k") if exists $ar->{$k}; }
        if (exists $ar->{cancel}) {
          my $cw = "$w.activeRun.cancel";
          my $cn = $req_obj_keys->($ar->{cancel}, $cw, [qw(operationId reason requestedAt leaseRevision members)]);
          $req_nonempty_str->($cn->{$_}, "$cw.$_") for qw(operationId requestedAt);
          my $cr = $req_str->($cn->{reason}, "$cw.reason");
          fail2("invalid $cw.reason '\''$cr'\''") unless $cr =~ /\A$TG_CANCEL_REASON\z/;
          $req_nonneg_int->($cn->{leaseRevision}, "$cw.leaseRevision") unless $cn->{leaseRevision}[0] eq "null";
          fail2("$cw.members must be an array (<=64)") unless $cn->{members}[0] eq "arr" && @{$cn->{members}[1]} <= 64;
          for my $i (0 .. $#{$cn->{members}[1]}) {
            my $mb = $req_obj_keys->($cn->{members}[1][$i], "$cw.members[$i]", [qw(pid start)]);
            $req_pos_int->($mb->{pid}, "$cw.members[$i].pid");
            $req_nonempty_str->($mb->{start}, "$cw.members[$i].start");
          }
        }
        $req_watch->($ar, "$w.activeRun.watch") if exists $ar->{watch};
      }
      if (exists $h->{pause}) {
        my $ps = $req_obj_keys->($h->{pause}, "$w.pause", [qw(state request slot holderPid holderStart revision)]);
        my $pt = $req_str->($ps->{state}, "$w.pause.state");
        fail2("invalid $w.pause.state '\''$pt'\''") unless $pt =~ /\A(?:prepared|actionable)\z/;
        $req_nonempty_str->($ps->{request}, "$w.pause.request");
        my $sl = $req_obj_keys->($ps->{slot}, "$w.pause.slot", [qw(kind receipt)]);
        my $sk = $req_str->($sl->{kind}, "$w.pause.slot.kind");
        fail2("invalid $w.pause.slot.kind '\''$sk'\''") unless $sk =~ /\A(?:normal|human-direct|ungrouped)\z/;
        $req_nonempty_str->($sl->{receipt}, "$w.pause.slot.receipt");
        $req_pos_int->($ps->{holderPid}, "$w.pause.holderPid");
        $req_str->($ps->{holderStart}, "$w.pause.holderStart");
        $req_nonneg_int->($ps->{revision}, "$w.pause.revision");
      }
      if (exists $h->{cancelledRuns}) {
        fail2("$w.cancelledRuns must be an array (<=20)") unless $h->{cancelledRuns}[0] eq "arr" && @{$h->{cancelledRuns}[1]} <= 20;
        my %seen_run;
        for my $i (0 .. $#{$h->{cancelledRuns}[1]}) {
          my $xw = "$w.cancelledRuns[$i]";
          my $xr = $req_obj_keys->($h->{cancelledRuns}[1][$i], $xw,
            [qw(runId headSha treeHash commandSummary reason outcome requestedAt endedAt)]);
          my $id = $req_nonempty_str->($xr->{runId}, "$xw.runId");
          fail2("duplicate $xw.runId") if $seen_run{$id}++;
          $req_sha->($xr->{$_}, "$xw.$_") for qw(headSha treeHash);
          $req_str->($xr->{commandSummary}, "$xw.commandSummary");
          my $xc = $req_str->($xr->{reason}, "$xw.reason");
          fail2("invalid $xw.reason '\''$xc'\''") unless $xc =~ /\A$TG_CANCEL_REASON\z/;
          my $xo = $req_str->($xr->{outcome}, "$xw.outcome");
          fail2("invalid $xw.outcome '\''$xo'\''") unless $xo =~ /\A(?:terminated|killed|ended)\z/;
          $req_nonempty_str->($xr->{$_}, "$xw.$_") for qw(requestedAt endedAt);
        }
      }
      if (exists $h->{timedOutRuns}) {
        fail2("$w.timedOutRuns must be an array (<=20)") unless $h->{timedOutRuns}[0] eq "arr" && @{$h->{timedOutRuns}[1]} <= 20;
        my %seen_run;
        for my $i (0 .. $#{$h->{timedOutRuns}[1]}) {
          my $xw = "$w.timedOutRuns[$i]";
          my $xr = $req_obj_keys->($h->{timedOutRuns}[1][$i], $xw,
            [qw(runId headSha treeHash commandSummary timeoutStatus activityAtTrigger progressAfterLastLockWait elapsedMs quietMs
                lockWaitProtectedMs groupOutcome planningBaseline triggeredAt endedAt)],
            [qw(lastHolderStalledPid holderStalledCount)]);
          my $id = $req_nonempty_str->($xr->{runId}, "$xw.runId");
          fail2("duplicate $xw.runId") if $seen_run{$id}++;
          $req_sha->($xr->{$_}, "$xw.$_") for qw(headSha treeHash);
          $req_str->($xr->{commandSummary}, "$xw.commandSummary");
          $req_timeout_fields->($xr, $xw);
        }
      }
      fail2("$w.verifiedFullRuns must be array") unless $h->{verifiedFullRuns}[0] eq "arr";
      fail2("$w.buildRuns must be array") if exists $h->{buildRuns} && $h->{buildRuns}[0] ne "arr";
      for my $item (map { my $k = $_; map { [$k, $_] } 0 .. $#{$h->{$k}[1]} } grep { exists $h->{$_} } qw(verifiedFullRuns buildRuns)) {
        my ($list, $i) = @$item;
        my $lw = "$w.$list\[$i]";
        my $vh = $req_obj_keys->($h->{$list}[1][$i], $lw,
          [qw(headSha tier commandHash commandSummary durationMs recordedAt), ($list eq "buildRuns" ? "reason" : ())],
          [qw(actualTier gateRevision)]);
        $req_sha->($vh->{headSha}, "$lw.headSha");
        my $tr = $req_str->($vh->{tier}, "$lw.tier");
        fail2("invalid $lw.tier '\''$tr'\''") unless $VALID_TG_TIER{$tr};
        if (exists $vh->{actualTier}) {
          my $at = $req_str->($vh->{actualTier}, "$lw.actualTier");
          fail2("invalid $lw.actualTier '\''$at'\''") unless $VALID_TG_RUN_TIER{$at};
        }
        $req_nonneg_int->($vh->{gateRevision}, "$lw.gateRevision") if exists $vh->{gateRevision};
        $req_nonempty_str->($vh->{commandHash}, "$lw.commandHash");
        $req_str->($vh->{commandSummary}, "$lw.commandSummary");
        $req_nonneg_int->($vh->{durationMs}, "$lw.durationMs");
        $req_nonempty_str->($vh->{recordedAt}, "$lw.recordedAt");
        if ($list eq "buildRuns") {
          my $br = $req_str->($vh->{reason}, "$lw.reason");
          fail2("invalid $lw.reason '\''$br'\''") unless $br =~ /\A(?:xcode|heavy-pattern|release-pattern)\z/;
        }
      }
      if ($h->{pendingFailureDiagnosis}[0] ne "null") {
        my $pf = $req_obj_keys->($h->{pendingFailureDiagnosis}, "$w.pendingFailureDiagnosis",
          [qw(headSha tier commandHash commandSummary exitCode durationMs failedAt diagnosisRequired)],
          [qw(actualTier gateRevision runId spawnFailureKind preExecUsageRejected outputEvidenceDigest evidenceKind timeoutStatus timeout)]);
        $req_sha->($pf->{headSha}, "$w.pendingFailureDiagnosis.headSha");
        my $tr = $req_str->($pf->{tier}, "$w.pendingFailureDiagnosis.tier");
        fail2("invalid $w.pendingFailureDiagnosis.tier '\''$tr'\''") unless $VALID_TG_TIER{$tr};
        if (exists $pf->{actualTier}) {
          my $at = $req_str->($pf->{actualTier}, "$w.pendingFailureDiagnosis.actualTier");
          fail2("invalid $w.pendingFailureDiagnosis.actualTier '\''$at'\''") unless $VALID_TG_RUN_TIER{$at};
        }
        $req_nonneg_int->($pf->{gateRevision}, "$w.pendingFailureDiagnosis.gateRevision") if exists $pf->{gateRevision};
        $req_nonempty_str->($pf->{runId}, "$w.pendingFailureDiagnosis.runId") if exists $pf->{runId};
        if (exists $pf->{spawnFailureKind} && $pf->{spawnFailureKind}[0] ne "null") {
          my $sfk = $req_str->($pf->{spawnFailureKind}, "$w.pendingFailureDiagnosis.spawnFailureKind");
          fail2("invalid $w.pendingFailureDiagnosis.spawnFailureKind '\''$sfk'\''") unless $VALID_TG_SPAWN{$sfk};
        }
        $req_bool->($pf->{preExecUsageRejected}, "$w.pendingFailureDiagnosis.preExecUsageRejected") if exists $pf->{preExecUsageRejected};
        $req_str->($pf->{outputEvidenceDigest}, "$w.pendingFailureDiagnosis.outputEvidenceDigest") if exists $pf->{outputEvidenceDigest};
        $req_evidence_kind->($pf, "$w.pendingFailureDiagnosis");
        $req_timeout->($pf, "$w.pendingFailureDiagnosis");
        $req_nonempty_str->($pf->{commandHash}, "$w.pendingFailureDiagnosis.commandHash");
        $req_str->($pf->{commandSummary}, "$w.pendingFailureDiagnosis.commandSummary");
        $req_pos_int->($pf->{exitCode}, "$w.pendingFailureDiagnosis.exitCode");
        $req_nonneg_int->($pf->{durationMs}, "$w.pendingFailureDiagnosis.durationMs");
        $req_nonempty_str->($pf->{failedAt}, "$w.pendingFailureDiagnosis.failedAt");
        $req_bool->($pf->{diagnosisRequired}, "$w.pendingFailureDiagnosis.diagnosisRequired");
      }
      fail2("$w.failureHistory must be array") unless $h->{failureHistory}[0] eq "arr";
      for my $i (0 .. $#{$h->{failureHistory}[1]}) {
        my $fh = $req_obj_keys->($h->{failureHistory}[1][$i], "$w.failureHistory[$i]",
          [qw(headSha tier commandHash exitCode durationMs failedAt causeCategory summary preventionHint diagnosedAt)],
          [qw(actualTier gateRevision runId spawnFailureKind preExecUsageRejected outputEvidenceDigest correctedCommandHash correctedTier reclassificationEvidenceSha256 evidenceKind timeoutStatus timeout)]);
        $req_sha->($fh->{headSha}, "$w.failureHistory[$i].headSha");
        my $tr = $req_str->($fh->{tier}, "$w.failureHistory[$i].tier");
        fail2("invalid $w.failureHistory[$i].tier '\''$tr'\''") unless $VALID_TG_TIER{$tr};
        if (exists $fh->{actualTier}) {
          my $at = $req_str->($fh->{actualTier}, "$w.failureHistory[$i].actualTier");
          fail2("invalid $w.failureHistory[$i].actualTier '\''$at'\''") unless $VALID_TG_RUN_TIER{$at};
        }
        $req_nonneg_int->($fh->{gateRevision}, "$w.failureHistory[$i].gateRevision") if exists $fh->{gateRevision};
        $req_nonempty_str->($fh->{runId}, "$w.failureHistory[$i].runId") if exists $fh->{runId};
        if (exists $fh->{spawnFailureKind} && $fh->{spawnFailureKind}[0] ne "null") {
          my $sfk = $req_str->($fh->{spawnFailureKind}, "$w.failureHistory[$i].spawnFailureKind");
          fail2("invalid $w.failureHistory[$i].spawnFailureKind '\''$sfk'\''") unless $VALID_TG_SPAWN{$sfk};
        }
        $req_bool->($fh->{preExecUsageRejected}, "$w.failureHistory[$i].preExecUsageRejected") if exists $fh->{preExecUsageRejected};
        $req_str->($fh->{outputEvidenceDigest}, "$w.failureHistory[$i].outputEvidenceDigest") if exists $fh->{outputEvidenceDigest};
        $req_evidence_kind->($fh, "$w.failureHistory[$i]");
        $req_timeout->($fh, "$w.failureHistory[$i]");
        $req_nonempty_str->($fh->{correctedCommandHash}, "$w.failureHistory[$i].correctedCommandHash") if exists $fh->{correctedCommandHash};
        if (exists $fh->{correctedTier}) {
          my $ct = $req_str->($fh->{correctedTier}, "$w.failureHistory[$i].correctedTier");
          fail2("invalid $w.failureHistory[$i].correctedTier '\''$ct'\''") unless $VALID_TG_RUN_TIER{$ct};
        }
        $req_nonempty_str->($fh->{reclassificationEvidenceSha256}, "$w.failureHistory[$i].reclassificationEvidenceSha256") if exists $fh->{reclassificationEvidenceSha256};
        $req_nonempty_str->($fh->{commandHash}, "$w.failureHistory[$i].commandHash");
        $req_pos_int->($fh->{exitCode}, "$w.failureHistory[$i].exitCode");
        $req_nonneg_int->($fh->{durationMs}, "$w.failureHistory[$i].durationMs");
        $req_nonempty_str->($fh->{failedAt}, "$w.failureHistory[$i].failedAt");
        my $cc = $req_str->($fh->{causeCategory}, "$w.failureHistory[$i].causeCategory");
        fail2("invalid $w.failureHistory[$i].causeCategory '\''$cc'\''") unless $VALID_TG_CAUSE{$cc};
        $req_nonempty_str->($fh->{summary}, "$w.failureHistory[$i].summary");
        $req_nonempty_str->($fh->{preventionHint}, "$w.failureHistory[$i].preventionHint");
        $req_nonempty_str->($fh->{diagnosedAt}, "$w.failureHistory[$i].diagnosedAt");
      }
      fail2("$w.overrides must be array") unless $h->{overrides}[0] eq "arr";
      for my $i (0 .. $#{$h->{overrides}[1]}) {
        my $ov = $req_obj_keys->($h->{overrides}[1][$i], "$w.overrides[$i]", [qw(headSha allowRepoWide reason grantedAt)]);
        $req_sha->($ov->{headSha}, "$w.overrides[$i].headSha");
        $req_bool->($ov->{allowRepoWide}, "$w.overrides[$i].allowRepoWide");
        $req_nonempty_str->($ov->{reason}, "$w.overrides[$i].reason");
        $req_nonempty_str->($ov->{grantedAt}, "$w.overrides[$i].grantedAt");
      }
      $req_nonneg_int->($h->{blockedCount}, "$w.blockedCount");
    };

    # Closed shapes of the visualGate section. The type of a field follows from its name.
    my %VG_KEYS = (
      section       => [qw(v gateId revision contract captures pendingRun runs failedCaptureDigests waiverRequest)],
      contract      => [qw(planRef digest platform fixedSize prototypeViewport viewports states themes nonUiPaths designs)],
      designs       => [qw(path sha256)],
      captures      => [qw(digest headSha fingerprint items)],
      items         => [qw(cell path sha256 width height scale settledBy chromeComplete)],
      pendingRun    => [qw(nonce clientRequestId role headSha fingerprint contractDigest captureDigest)],
      runs          => [qw(nonce taskId clientRequestId role headSha fingerprint contractDigest captureDigest replyPath replySha256 verdict findings)],
      findings      => [qw(id cell dimension kind scope severity evidence)],
      waiverRequest => [qw(id path sha256 runTaskId)],
      drop          => [qw(nonce)],
    );
    my %VG_ENUM = (platform => qr/\A(?:desktop|mobile|web)\z/, role => qr/\A(?:UI_A|CR_REVIEWER)\z/, verdict => qr/\A(?:PASS|FAIL)\z/,
                   gateId => qr/\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/);
    my $validate_visual;
    $validate_visual = sub {
      my ($n, $kind, $w) = @_;
      my $h = $req_obj_keys->($n, $w, $VG_KEYS{$kind});
      for my $k (sort keys %$h) {
        my ($v, $at) = ($h->{$k}, "$w.$k");
        if ($k =~ /\A(?:designs|items|runs|findings)\z/) {
          fail2("$at must be an array") unless $v->[0] eq "arr";
          $validate_visual->($v->[1][$_], $k, "${at}[$_]") for 0 .. $#{$v->[1]};
        }
        elsif ($k =~ /\A(?:contract|captures|pendingRun|waiverRequest)\z/) { $validate_visual->($v, $k, $at) if $v->[0] ne "null"; }
        elsif ($k =~ /\A(?:viewports|states|themes|nonUiPaths|failedCaptureDigests)\z/) { $req_str_arr->($v, $at); }
        elsif ($k =~ /\A(?:v|width|height|scale)\z/) { $req_pos_int->($v, $at); }
        elsif ($k eq "revision") { $req_nonneg_int->($v, $at); }
        elsif ($k =~ /\A(?:fixedSize|chromeComplete)\z/) { $req_bool->($v, $at); }
        elsif ($k eq "headSha") { $req_sha->($v, $at); }
        else {
          my $s = $req_nonempty_str->($v, $at);
          fail2("$at must be a SHA-256") if $k =~ /(?:sha256|digest|fingerprint)\z/i && $s !~ /\A[0-9a-f]{64}\z/;
          fail2("invalid $at") if $VG_ENUM{$k} && $s !~ $VG_ENUM{$k};
        }
      }
      return $h;
    };

    my $validate_state_ast = sub {
      my ($ast) = @_;
      fail2("state must be a JSON object") unless defined($ast) && $ast->[0] eq "obj";
      my $s = $ast->[1];
      my @core = qw(schemaVersion worktreeRoot gitCommonDir taskBranch stage createdAt updatedAt taskMeta mergeState planCalibration crState ownership);
      my %allowed = map { $_ => 1 } (@core, "testGate", "buildRootId", "visualGate");
      for my $k (@core) { fail2("state.$k is required") unless exists $s->{$k}; }
      for my $k (keys %$s) { fail2("unknown key state.$k") unless $allowed{$k}; }
      if (!exists $s->{testGate}) {
        $s->{testGate} = $default_test_gate_ast->();
      }
      $validate_test_gate_ast->($s->{testGate}, "testGate");
      $validate_visual->($s->{visualGate}, "section", "visualGate") if exists $s->{visualGate};
      fail2("unsupported schemaVersion") unless $req_pos_int->($s->{schemaVersion}, "schemaVersion") == 1;
      $req_nonempty_str->($s->{worktreeRoot}, "worktreeRoot");
      $req_nonempty_str->($s->{gitCommonDir}, "gitCommonDir");
      $req_nonempty_str->($s->{taskBranch}, "taskBranch");
      $req_nonempty_str->($s->{createdAt}, "createdAt");
      $req_nonempty_str->($s->{updatedAt}, "updatedAt");
      if (exists $s->{buildRootId}) {
        fail2("buildRootId must be 32 hexadecimal digits")
          unless $req_str->($s->{buildRootId}, "buildRootId") =~ /\A[0-9a-f]{32}\z/;
      }
      my $st = $req_str->($s->{stage}, "stage");
      fail2("invalid stage '\''$st'\''") unless $VALID_STAGE{$st};

      my $tm = $req_obj_keys->($s->{taskMeta}, "taskMeta", [qw(taskTitle targetBranch baseRef expectedBaseSha planCommitSha taskDir planDocRef hasTrellis workflowTier tddExemptReason implementationAuthorized publishAuthorized coordinatorThreadId taskThreadId uiMockupRef uiConstraints testCommand expectedTestIds completionEvidence modelConfig)]);
      for my $k (qw(taskTitle targetBranch baseRef taskDir planDocRef tddExemptReason coordinatorThreadId taskThreadId uiMockupRef uiConstraints testCommand)) {
        $req_str->($tm->{$k}, "taskMeta.$k");
      }
      $req_sha_or_empty->($tm->{expectedBaseSha}, "taskMeta.expectedBaseSha");
      $req_sha_or_empty->($tm->{planCommitSha}, "taskMeta.planCommitSha");
      $req_bool->($tm->{hasTrellis}, "taskMeta.hasTrellis");
      $req_bool->($tm->{implementationAuthorized}, "taskMeta.implementationAuthorized");
      $req_bool->($tm->{publishAuthorized}, "taskMeta.publishAuthorized");
      my $tier = $req_str->($tm->{workflowTier}, "taskMeta.workflowTier");
      fail2("invalid taskMeta.workflowTier '\''$tier'\''") unless $VALID_TIER{$tier};
      $req_str_arr->($tm->{expectedTestIds}, "taskMeta.expectedTestIds");
      $req_str_arr->($tm->{completionEvidence}, "taskMeta.completionEvidence");
      fail2("taskMeta.modelConfig must be a JSON object") unless $tm->{modelConfig}[0] eq "obj";

      my $ms = $req_obj_keys->($s->{mergeState}, "mergeState", [qw(contractSha preMergeHead postRedHead postBlueHead postRedHeadStatus postBlueHeadStatus lastVerifiedStage lastRedInputTree lastRedInputPaths activeMergeIntent)]);
      for my $k (qw(contractSha preMergeHead postRedHead postBlueHead)) { $req_sha_or_empty->($ms->{$k}, "mergeState.$k"); }
      fail2("invalid mergeState.postRedHeadStatus") unless $VALID_HEAD_STATUS{$req_str->($ms->{postRedHeadStatus}, "mergeState.postRedHeadStatus")};
      fail2("invalid mergeState.postBlueHeadStatus") unless $VALID_HEAD_STATUS{$req_str->($ms->{postBlueHeadStatus}, "mergeState.postBlueHeadStatus")};
      fail2("invalid mergeState.lastVerifiedStage") unless $VALID_VERIFIED_STAGE{$req_str->($ms->{lastVerifiedStage}, "mergeState.lastVerifiedStage")};
      $req_str->($ms->{lastRedInputTree}, "mergeState.lastRedInputTree");
      $req_str_arr->($ms->{lastRedInputPaths}, "mergeState.lastRedInputPaths");
      if ($ms->{activeMergeIntent}[0] ne "null") {
        my $ami = $req_obj_keys->($ms->{activeMergeIntent}, "mergeState.activeMergeIntent", [qw(step preHead sourceSha expectedTreeHash patchHash)]);
        for my $k (qw(step preHead sourceSha expectedTreeHash patchHash)) { $req_nonempty_str->($ami->{$k}, "activeMergeIntent.$k"); }
      }

      my $pc = $req_obj_keys->($s->{planCalibration}, "planCalibration", [qw(status taskDir planDocRef planCommitSha implementedSha calibratedAt changedFiles keyContracts testCommand expectedTestIds verifiedTests redToGreenEvidence alignmentSummary minorAdjustments crFocusNotes)]);
      fail2("invalid planCalibration.status") unless $VALID_CAL_STATUS{$req_str->($pc->{status}, "planCalibration.status")};
      for my $k (qw(taskDir planDocRef calibratedAt testCommand redToGreenEvidence alignmentSummary)) { $req_str->($pc->{$k}, "planCalibration.$k"); }
      $req_sha_or_empty->($pc->{planCommitSha}, "planCalibration.planCommitSha");
      $req_sha_or_empty->($pc->{implementedSha}, "planCalibration.implementedSha");
      for my $k (qw(changedFiles keyContracts expectedTestIds verifiedTests minorAdjustments crFocusNotes)) {
        $req_str_arr->($pc->{$k}, "planCalibration.$k");
      }

      my $cr = $req_obj_keys->($s->{crState}, "crState", [qw(reviewedBaseSha lastReviewedHead verifiedSha prUrl publishStatus)]);
      for my $k (qw(reviewedBaseSha lastReviewedHead verifiedSha)) { $req_sha_or_empty->($cr->{$k}, "crState.$k"); }
      $req_str->($cr->{prUrl}, "crState.prUrl");
      fail2("invalid crState.publishStatus") unless $VALID_PUB_STATUS{$req_str->($cr->{publishStatus}, "crState.publishStatus")};

      my $ow = $req_obj_keys->($s->{ownership}, "ownership", [qw(allDelegates replaySlots simulators buildOutputs)]);
      for my $k (qw(allDelegates replaySlots simulators buildOutputs)) { fail2("ownership.$k must be array") unless $ow->{$k}[0] eq "arr"; }
      for my $i (0 .. $#{$ow->{allDelegates}[1]}) { $validate_delegate_ast->($ow->{allDelegates}[1][$i], "ownership.allDelegates[$i]"); }
      for my $i (0 .. $#{$ow->{replaySlots}[1]})  { $validate_replay_ast->($ow->{replaySlots}[1][$i], "ownership.replaySlots[$i]"); }
      for my $i (0 .. $#{$ow->{simulators}[1]})   { $validate_sim_ast->($ow->{simulators}[1][$i], "ownership.simulators[$i]"); }
      for my $i (0 .. $#{$ow->{buildOutputs}[1]}) { $validate_bo_ast->($ow->{buildOutputs}[1][$i], "ownership.buildOutputs[$i]"); }
    };

    my $check_identity = sub {
      my ($ast, $wt, $branch, $allow_bm) = @_;
      my $s = $ast->[1];
      fail2("state worktreeRoot mismatch (stored=$s->{worktreeRoot}[1], current=$wt)")
        unless $s->{worktreeRoot}[1] eq $wt;
      if (!$allow_bm && $s->{taskBranch}[1] ne $branch) {
        fail2("state taskBranch mismatch (stored=$s->{taskBranch}[1], current=$branch)");
      }
    };

    my $new_build_root_id = sub {
      open(my $fh, "<:raw", "/dev/urandom") or fail2("cannot open /dev/urandom: $!");
      my $got = read($fh, my $bytes, 16);
      close $fh;
      fail2("cannot read /dev/urandom") unless defined($got) && $got == 16;
      return $S->(unpack("H*", $bytes));
    };

    # Resolve the part of a path that exists and normalize the rest, like os.path.realpath in Python.
    my $canonical = sub {
      my ($path, $folder) = map { Encode::encode("UTF-8", $_) } @_;
      $path = "$folder/$path" unless $path =~ m{\A/};
      my ($found, $links, @rest) = ("", 0, split(m{/}, $path));
      while (@rest) {
        my $name = shift @rest;
        next if $name eq "" || $name eq ".";
        if ($name eq "..") { $found =~ s{/[^/]*\z}{}; next; }
        my $target = $links < 64 ? readlink("$found/$name") : undef;
        if (defined $target) {
          $links++;
          $found = "" if $target =~ m{\A/};
          unshift @rest, split(m{/}, $target);
          next;
        }
        $found .= "/$name";
      }
      return length($found) ? $found : "/";
    };

    # The ID of the managed root that holds a canonical path, "" directly below the folder of all roots, or undef.
    my $build_root_of = sub {
      my ($path) = @_;
      my $home = $dec_utf8->($ENV{HOME} || (getpwuid($<))[7]);
      my $base = $canonical->("$home/.t3/scratch/build/v1", "/");
      return undef unless "$path/" =~ m{\A\Q$base\E/(.*)\z}s;
      my (undef, $id) = split(m{/}, $1);
      return defined($id) ? $id : "";
    };

    my $check_expected_state = sub {
      my ($st_file, $ast, $created, $id) = @_;
      my $s = $ast->[1];
      fail2("the state is cleaned up") if $s->{stage}[1] eq "cleaned-up";
      my $current = exists $s->{buildRootId} ? $s->{buildRootId}[1] : "none";
      fail2("the state is not the expected one") unless $s->{createdAt}[1] eq $dec_utf8->($created) && $current eq $id;
      # The start of a cleanup leaves this mark under the lock that this process holds (buildoutputs/register.py).
      (my $mark = $st_file) =~ s{[^/]+\z}{t3-build-cleanup.json};
      return unless -e $mark || -l $mark;
      my $m = $read_typed_file->($mark, "cleanup mark")->[1];
      my $marked = $m->{buildRootId}[0] eq "str" ? $m->{buildRootId}[1] : "none";
      fail2("the cleanup of this worktree has started") if $m->{createdAt}[1] eq $s->{createdAt}[1] && $marked eq $current;
    };

    my $merge_patch = sub {
      my ($ast, $patch_ast, $is_init) = @_;
      fail2("patch payload must be a JSON object") unless $patch_ast->[0] eq "obj";
      my $p = $patch_ast->[1];
      # A new state always gets its own ID.
      delete $p->{buildRootId} if $is_init;
      my %allowed = map { $_ => 1 } qw(stage taskMeta mergeState crState);
      for my $k (keys %$p) {
        if ($k eq "planCalibration") {
          fail2("planCalibration cannot be modified via init/patch — use record-calibration");
        }
        if ($k eq "testGate") {
          fail2("testGate cannot be modified via init/patch — use update-test-gate");
        }
        fail2("visualGate cannot be modified via init/patch — use t3-visual-gate.py") if $k eq "visualGate";
        fail2("cannot modify top-level key '\''$k'\'' via patch (use upsert-* for ownership)") unless $allowed{$k};
      }
      if (exists $p->{stage}) {
        my $ns = $req_str->($p->{stage}, "stage");
        my $cur_stage = $ast->[1]{stage}[1];
        fail2("stage '\''stage2-calibrated'\'' can only be set by record-calibration")
          if $ns eq "stage2-calibrated";
        if ($ns eq "stage3-cr-pr" && $ast->[1]{planCalibration}[1]{status}[1] !~ /\A(?:passed|passed-with-notes)\z/) {
          fail2("cannot enter stage3-cr-pr before record-calibration passes");
        }
        if ($ns ne $cur_stage) {
          if (!$is_init && exists $ast->[1]{testGate} && $ast->[1]{testGate}[1]{activeRun}[0] ne "null") {
            fail2("cannot change stage while final-gate activeRun is in progress (settle or abort-run first)");
          }
          $ast->[1]{stage} = $p->{stage};
          if ($cur_stage eq "stage1-planning" || $ns eq "stage1-planning" || $ns eq "stage2-implementing" || $ns eq "stage3-cr-pr") {
            $ast->[1]{testGate} = $default_test_gate_ast->() unless exists $ast->[1]{testGate};
            my $cur_rev = int($ast->[1]{testGate}[1]{revision}[1]);
            $ast->[1]{testGate}[1]{revision} = $N->($cur_rev + 1);
            $ast->[1]{testGate}[1]{scope} = $S->("focused-only");
            $ast->[1]{testGate}[1]{lease} = $NULL->();
          }
        }
        if ($ns eq "stage1-planning") {
          $ast->[1]{planCalibration} = $default_cal_ast->();
          if ($ast->[1]{mergeState}[1]{lastVerifiedStage}[1] eq "calibrated") {
            $ast->[1]{mergeState}[1]{lastVerifiedStage} = $S->("unset");
          }
        }
      }
      for my $sec (qw(taskMeta mergeState crState)) {
        next unless exists $p->{$sec};
        fail2("patch.$sec must be a JSON object") unless $p->{$sec}[0] eq "obj";
        my $sh = $p->{$sec}[1];
        for my $fk (keys %$sh) {
          if ($sec eq "mergeState" && $fk eq "lastVerifiedStage") {
            my $lv = $req_str->($sh->{$fk}, "mergeState.lastVerifiedStage");
            fail2("mergeState.lastVerifiedStage '\''calibrated'\'' can only be set by record-calibration")
              if $lv eq "calibrated";
          }
          $ast->[1]{$sec}[1]{$fk} = $sh->{$fk};
        }
      }
    };

    my $run_git_raw = sub {
      my ($dir, @args) = @_;
      my $pid = open(my $gh, "-|");
      fail2("fork failed") unless defined $pid;
      if ($pid == 0) {
        open(STDERR, ">", "/dev/null");
        exec("git", "-C", $dir, @args) or exit 127;
      }
      binmode($gh, ":raw");
      local $/; my $out = <$gh>;
      close $gh;
      return ($?, defined $out ? $out : "");
    };

    my $head_of = sub {
      my ($rc, $sha) = $run_git_raw->($_[0], "rev-parse", "--verify", "HEAD");
      $sha =~ s/\s+//g;
      fail2("cannot resolve HEAD") if $rc != 0 || $sha !~ /\A[0-9a-f]{40,64}\z/;
      return $sha;
    };

    # A child worktree stays gated when the state of its host is lost, so it gets the marker before its registration.
    my $copy_visual_marker = sub {
      my ($st_file, $common, $child) = @_;
      my $marker = dirname($st_file) . "/t3-visual-gate.json";
      return unless (-l $marker || -e $marker) && length($child) && -d Encode::encode("UTF-8", $child);
      my $raw = Encode::encode("UTF-8", $child);
      my ($rc, $dirs) = $run_git_raw->($raw, "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir");
      my ($dir, $its_common) = split /\n/, $dirs;
      fail2("cannot mark the child worktree $child for the visual gate")
        if $rc != 0 || !defined($its_common) || Cwd::abs_path($its_common) ne Encode::encode("UTF-8", $common);
      return if Cwd::abs_path($dir) eq dirname($st_file);
      my $bytes = $read_raw_file->($marker, "visual gate marker");
      $parse_typed_json->($bytes, "visual gate marker");
      $commit_bytes_atomically->("$dir/t3-visual-gate.json", $bytes);
    };

    # Exact-byte, literal-pathspec, submodule-aware tree hash at exact $rev!
    my $compute_red_tree_bytes = sub {
      my ($root, $rev, $raw_paths_ref) = @_;
      my (%seen, @paths);
      for my $p (@$raw_paths_ref) {
        next unless defined $p && length($p) > 0;
        fail2("empty or NUL-containing path in compute-red-tree") if index($p, "\0") >= 0;
        if ($p =~ m{\A/|/\z|//|\A\.\.?(?:/|\z)|/\.\.?(?:/|\z)}) {
          my $p_disp = $dec_utf8->($p);
          fail2("non-canonical repo-relative path '\''$p_disp'\'' (no leading /, ./, trailing /, //, or . / .. segments)");
        }
        next if $seen{$p}++;
        push @paths, $p;
      }
      @paths = sort @paths;
      fail2("no paths provided to compute-red-tree") unless @paths;

      # Discover all gitlink submodules at $rev to reject unsupported submodule-internal paths.
      my ($rc_all, $all_out) = $run_git_raw->($root, "--literal-pathspecs", "ls-tree", "-r", "-z", $rev);
      fail2("git ls-tree failed at $rev") if $rc_all != 0;
      my %gitlinks;
      for my $ent (split /\0/, $all_out) {
        if ($ent =~ /\A160000 commit [0-9a-f]{40,64}\t(.+)\z/s) {
          $gitlinks{$1} = 1;
        }
      }

      my $ctx = Digest::SHA->new(256);
      my $missing = 0;
      for my $p (@paths) {
        # Reject any path strictly inside a gitlink submodule!
        for my $gl (keys %gitlinks) {
          if (index($p, "$gl/") == 0) {
            my ($p_disp, $gl_disp) = ($dec_utf8->($p), $dec_utf8->($gl));
            fail2("submodule-internal path '\''$p_disp'\'' is unsupported — track the submodule gitlink path '\''$gl_disp'\'' directly");
          }
        }
        my ($rc, $out) = $run_git_raw->($root, "--literal-pathspecs", "ls-tree", "-z", $rev, "--", $p);
        fail2("git ls-tree failed for path") if $rc != 0;
        if (length $out) {
          if ($out =~ /\A160000 commit /) {
            $ctx->add("gitlink\0" . length($p) . "\0$p\0$out\0");
          } else {
            $ctx->add("present\0" . length($p) . "\0$p\0$out\0");
          }
        } else {
          $missing++;
          $ctx->add("missing\0" . length($p) . "\0$p\0");
        }
      }
      return ("v1:" . $ctx->hexdigest, scalar(@paths), $missing);
    };

    if ($op eq "init") {
      my ($in_file, $st_file, $wt_raw, $common_raw, $branch_raw, $now, $marker_state) = @ARGV;
      my ($wt, $common, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($common_raw), $dec_utf8->($branch_raw));
      my $ast = $default_state_ast->($wt, $common, $branch, $now);
      if (length($in_file) && -s $in_file) {
        my $patch = $read_typed_file->($in_file, "init input");
        $merge_patch->($ast, $patch, 1);
      }
      $ast->[1]{buildRootId} = $new_build_root_id->();
      $validate_state_ast->($ast);
      my $marker = dirname($st_file) . "/t3-visual-gate.json";
      if ($marker_state eq "gated") {
        my $task = $read_typed_file->($marker, "marker")->[1];
        fail2("this worktree still belongs to the unfinished visual task of the branch $task->{branch}[1]. Finish it there, or run "
          . "reset --confirm --force, then init again") if $task->{owner}[1] eq $wt && $task->{branch}[1] ne $branch;
      }
      # A task without a flow record has no other place for its requirement than the marker.
      my $tm = $ast->[1]{taskMeta}[1];
      if ($marker_state =~ /\A(?:none|released)\z/ && $tm->{coordinatorThreadId}[1] eq "") {
        if ($tm->{uiMockupRef}[1] =~ /\S/ || grep { $_ eq "VISUAL_GATE=required" } split /[,\s]+/, $tm->{uiConstraints}[1]) {
          $commit_ast_atomically->($marker, $O->({v => $N->(1), owner => $S->($wt), branch => $S->($branch),
                                                  coordinator => $S->(""), task => $S->("")}));
        } elsif ($marker_state eq "released") {
          unlink($marker) or fail2("cannot remove $marker: $!");
        }
      }
      # The archive of an earlier state must not release the task of this one.
      my $release = dirname($st_file) . "/t3-visual-gate.released";
      unlink($release) or $!{ENOENT} or fail2("cannot remove $release: $!");
      $commit_ast_atomically->($st_file, $ast);
      exit 0;
    }

    if ($op eq "patch") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now, $visual_raw) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my $patch = $read_typed_file->($in_file, "patch input");
      my $from = $ast->[1]{stage}[1];
      $merge_patch->($ast, $patch, 0);
      fail2($dec_utf8->($visual_raw))
        if length($visual_raw) && $from eq "stage1-planning" && $ast->[1]{stage}[1] eq "stage2-implementing";
      my $cur_rev = int($ast->[1]{testGate}[1]{revision}[1]);
      $ast->[1]{testGate}[1]{revision} = $N->($cur_rev + 1);
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $commit_ast_atomically->($st_file, $ast);
      exit 0;
    }

    if ($op eq "update-test-gate") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now, $exp_rev) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      fail2("update-test-gate requires --expected-revision <non-negative int>")
        unless defined($exp_rev) && $exp_rev =~ /\A[0-9]+\z/;
      my $cur_rev = int($ast->[1]{testGate}[1]{revision}[1]);
      fail2("STATE_CONFLICT: expected testGate.revision=$exp_rev, got $cur_rev")
        unless $cur_rev == int($exp_rev);
      my $tg_ast = $read_typed_file->($in_file, "testGate payload");
      $validate_test_gate_ast->($tg_ast, "testGate");
      my $next_rev = $cur_rev + 1;
      $tg_ast->[1]{revision} = $N->($next_rev);
      $ast->[1]{testGate} = $tg_ast;
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $commit_ast_atomically->($st_file, $ast);
      print "TEST_GATE_SCOPE=" . $tg_ast->[1]{scope}[1] . "\nTEST_GATE_REVISION=$next_rev\nUPDATED_AT=$now\n";
      exit 0;
    }

    if ($op eq "update-visual-gate") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now, $vop, $gate_id, $exp_rev) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my %kind = ("set-contract" => "contract", "set-captures" => "captures", "start-run" => "pendingRun",
                  "finish-run" => "runs", "drop-run" => "drop", "set-waiver-request" => "waiverRequest");
      fail2("update-visual-gate: unknown --op $vop") unless $kind{$vop};
      my $in = $read_typed_file->($in_file, "visualGate payload");
      my $p = $validate_visual->($in, $kind{$vop}, $vop);
      my $sec = $ast->[1]{visualGate};
      if (!$sec) {
        fail2("STATE_CONFLICT: the state has no visualGate section") unless $vop eq "set-contract" && $exp_rev eq "0";
        fail2("this worktree is not gated") unless -f dirname($st_file) . "/t3-visual-gate.json";
        $sec = $O->({v => $N->(1), gateId => $S->($dec_utf8->($gate_id)), revision => $N->(0), contract => $NULL->(),
                     captures => $NULL->(), pendingRun => $NULL->(), runs => $A->([]), failedCaptureDigests => $A->([]),
                     waiverRequest => $NULL->()});
        $ast->[1]{visualGate} = $sec;
      }
      my $g = $sec->[1];
      my $rev = $g->{revision}[1];
      my $same = sub { $J->encode($ast_to_plain->($_[0])) eq $J->encode($ast_to_plain->($_[1])) };
      my $done = sub { print "VISUAL_GATE_ID=$g->{gateId}[1]\nVISUAL_GATE_REVISION=$g->{revision}[1]\n"; exit 0; };
      fail2("STATE_CONFLICT: expected gate ID $gate_id, got $g->{gateId}[1]") unless $g->{gateId}[1] eq $gate_id;
      if ($vop eq "finish-run") {
        my ($known) = grep { $_->[1]{taskId}[1] eq $p->{taskId}[1] } @{$g->{runs}[1]};
        $done->() if $known && $same->($known, $in);
        fail2("this delegate already has another recorded run") if $known;
      }
      fail2("STATE_CONFLICT: expected visualGate.revision=$exp_rev, got $rev") unless $rev == int($exp_rev);
      my $open = $g->{pendingRun}[0] ne "null" ? $g->{pendingRun}[1] : undef;
      my $val = sub { $_[0]{$_[1]}[1] };
      # A failure belongs to one contract and one set of captures.
      my $attempt = sub { sha256_hex(join(" ", @_)) };
      my %is_failed = map { $_->[1] => 1 } @{$g->{failedCaptureDigests}[1]};
      if ($vop =~ /\A(?:set-captures|start-run|finish-run)\z/ && $val->($p, "headSha") ne $head_of->($wt_raw)) {
        fail2("HEAD_CHANGED: HEAD is not " . $val->($p, "headSha"));
      }
      if ($vop eq "set-contract") {
        fail2("a Judge run is open") if $open;
        if ($g->{contract}[0] ne "null") {
          my $old = $g->{contract}[1];
          for my $pair (map({ [$_, $old, $p] } qw(viewports states themes)), ["nonUiPaths", $p, $old]) {
            my ($k, $small, $large) = @$pair;
            my %has = map { $_->[1] => 1 } @{$large->{$k}[1]};
            fail2("the contract narrows $k") if grep { !$has{$_->[1]} } @{$small->{$k}[1]};
          }
          fail2("the contract narrows fixedSize") if $old->{fixedSize}[1] && !$p->{fixedSize}[1];
        }
        $g->{contract} = $in;
      } elsif ($vop eq "set-captures") {
        fail2("the contract is missing") if $g->{contract}[0] eq "null";
        fail2("a Judge run is open") if $open;
        if ($g->{captures}[0] ne "null" && $val->($g->{captures}[1], "fingerprint") ne $val->($p, "fingerprint")) {
          $g->{failedCaptureDigests} = $A->([]);
        } elsif ($is_failed{$attempt->($val->($g->{contract}[1], "digest"), $val->($p, "digest"))}) {
          fail2("CAPTURES_FAILED: the Judge already failed these captures");
        }
        $g->{captures} = $in;
      } elsif ($vop eq "start-run") {
        fail2("contract or captures are missing") if grep { $g->{$_}[0] eq "null" } qw(contract captures);
        $done->() if $open && $same->($g->{pendingRun}, $in);
        fail2("a Judge run is open") if $open;
        my $c = $g->{captures}[1];
        fail2("the run has other inputs than the recorded contract and captures")
          unless $val->($p, "contractDigest") eq $val->($g->{contract}[1], "digest")
            && $val->($p, "captureDigest") eq $val->($c, "digest") && $val->($p, "fingerprint") eq $val->($c, "fingerprint");
        fail2("CAPTURES_FAILED: the Judge already failed these captures")
          if $is_failed{$attempt->($val->($p, "contractDigest"), $val->($p, "captureDigest"))};
        fail2("this batch already has a recorded run")
          if grep { $val->($_->[1], "clientRequestId") eq $val->($p, "clientRequestId") } @{$g->{runs}[1]};
        $g->{pendingRun} = $in;
      } elsif ($vop eq "finish-run") {
        fail2("no Judge run is open") unless $open;
        for my $k (@{$VG_KEYS{pendingRun}}) {
          fail2("the run differs from the open one in $k") if $val->($p, $k) ne $val->($open, $k);
        }
        my @d = grep { $_->[1]{taskId}[1] eq $p->{taskId}[1] } @{$ast->[1]{ownership}[1]{allDelegates}[1]};
        my $d = @d == 1 ? $d[0][1] : undef;
        fail2("the registered delegate does not match the open run")
          unless $d && $val->($d, "step") eq "visual-judge" && !$val->($d, "hasWorktree") && $val->($d, "terminalState") eq "completed"
            && !grep { $val->($d, $_) ne $val->($open, $_) } qw(clientRequestId role headSha);
        my $path = Encode::encode("UTF-8", $val->($p, "replyPath"));
        fail2("the stored reply is no regular file") if -l $path || !-f $path;
        sysopen(my $fh, $path, O_RDONLY | $O_NOFOLLOW) or fail2("cannot open the stored reply: $!");
        binmode($fh, ":raw");
        my $raw = do { local $/; <$fh> };
        close $fh;
        fail2("the stored reply has another digest") unless defined($raw) && sha256_hex($raw) eq $val->($p, "replySha256");
        $raw = $1 if $raw =~ /^ {0,3}(?:`{3,}|~{3,})[^\n]*\n(.*?)^ {0,3}(?:`{3,}|~{3,})\s*$/ms;
        my $reply = $parse_typed_json->($raw, "stored reply");
        fail2("the stored reply is no object") unless $reply->[0] eq "obj";
        for my $k (qw(nonce captureDigest verdict)) {
          fail2("the stored reply has another $k")
            unless exists $reply->[1]{$k} && $req_str->($reply->[1]{$k}, "reply.$k") eq $val->($p, $k);
        }
        push @{$g->{runs}[1]}, $in;
        # The run of the last waiver request stays readable for its approval.
        my $keep = $g->{waiverRequest}[0] eq "null" ? "" : $val->($g->{waiverRequest}[1], "runTaskId");
        my $extra = @{$g->{runs}[1]} - 20;
        $g->{runs} = $A->([grep { $extra-- <= 0 || $val->($_->[1], "taskId") eq $keep } @{$g->{runs}[1]}]);
        push @{$g->{failedCaptureDigests}[1]}, $S->($attempt->($val->($p, "contractDigest"), $val->($p, "captureDigest")))
          if $val->($p, "verdict") eq "FAIL";
        $g->{pendingRun} = $NULL->();
      } elsif ($vop eq "drop-run") {
        fail2("no such Judge run is open") unless $open && $val->($open, "nonce") eq $val->($p, "nonce");
        fail2("the delegate of this run is still active")
          if grep { $val->($_->[1], "clientRequestId") eq $val->($open, "clientRequestId") && $val->($_->[1], "terminalState") eq "active" }
            @{$ast->[1]{ownership}[1]{allDelegates}[1]};
        $g->{pendingRun} = $NULL->();
      } else {
        fail2("invalid waiver ID") unless $val->($p, "id") =~ /\Avw-[0-9a-f]{32}\z/;
        my $last = $g->{runs}[1][-1];
        fail2("the waiver is not for the newest failed run")
          unless $last && $val->($last->[1], "taskId") eq $val->($p, "runTaskId") && $val->($last->[1], "verdict") eq "FAIL";
        $g->{waiverRequest} = $in;
      }
      $g->{revision} = $N->($rev + 1);
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $commit_ast_atomically->($st_file, $ast);
      $done->();
    }

    if ($op eq "increment-test-blocked") {
      my ($st_file, $wt_raw, $branch_raw, $now) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my $cur_cnt = int($ast->[1]{testGate}[1]{blockedCount}[1]);
      my $cur_rev = int($ast->[1]{testGate}[1]{revision}[1]);
      $ast->[1]{testGate}[1]{blockedCount} = $N->($cur_cnt + 1);
      $ast->[1]{testGate}[1]{revision} = $N->($cur_rev + 1);
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $commit_ast_atomically->($st_file, $ast);
      print "TEST_GATE_BLOCKED_COUNT=" . ($cur_cnt + 1) . "\nTEST_GATE_REVISION=" . ($cur_rev + 1) . "\n";
      exit 0;
    }

    if ($op eq "upsert-delegate") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my $rec_ast = $read_typed_file->($in_file, "delegate record");
      fail2("delegate record must be a JSON object") unless $rec_ast->[0] eq "obj";
      my $rh = $rec_ast->[1];
      my %dk = map { $_ => 1 } qw(role step generation clientRequestId taskId childThreadId link hasWorktree canonicalWorktreePath branch headSha terminalState disposition);
      for my $k (keys %$rh) { fail2("unknown delegate field '\''$k'\''") unless $dk{$k}; }
      my $in_tid  = exists $rh->{taskId}          ? $req_str->($rh->{taskId}, "delegate.taskId")                   : "";
      my $in_crid = exists $rh->{clientRequestId} ? $req_str->($rh->{clientRequestId}, "delegate.clientRequestId") : "";
      fail2("delegate requires non-empty taskId or clientRequestId") unless length($in_tid) || length($in_crid);

      my $list = $ast->[1]{ownership}[1]{allDelegates}[1];
      my ($idx_tid, $idx_crid) = (-1, -1);
      for my $i (0 .. $#$list) {
        my $ch = $list->[$i][1];
        if (length($in_tid) && $ch->{taskId}[1] eq $in_tid) {
          fail2("duplicate taskId in stored state") if $idx_tid >= 0;
          $idx_tid = $i;
        }
        if (length($in_crid) && $ch->{clientRequestId}[1] eq $in_crid) {
          fail2("duplicate clientRequestId in stored state") if $idx_crid >= 0;
          $idx_crid = $i;
        }
      }
      if ($idx_tid >= 0 && $idx_crid >= 0 && $idx_tid != $idx_crid) {
        fail2("conflicting delegate identity: taskId and clientRequestId match different existing entries");
      }
      my $idx = ($idx_tid >= 0) ? $idx_tid : $idx_crid;

      if ($idx >= 0) {
        # Merge update onto existing entry; preserve omitted fields & reject immutable identity mutation!
        my $cur = $list->[$idx][1];
        my %merged = %$cur;
        for my $imm (qw(role step clientRequestId taskId childThreadId)) {
          next unless exists $rh->{$imm};
          my $nv = $req_str->($rh->{$imm}, "delegate.$imm");
          if (length($cur->{$imm}[1]) && length($nv) && $nv ne $cur->{$imm}[1]) {
            fail2("refusing immutable delegate.$imm change (\x27$cur->{$imm}[1]\x27 -> \x27$nv\x27)");
          }
          $merged{$imm} = $S->($nv) if length($nv);
        }
        if (exists $rh->{generation}) {
          my $ng = $req_pos_int->($rh->{generation}, "delegate.generation");
          fail2("refusing immutable delegate.generation change") if $ng != int($cur->{generation}[1]);
        }
        if (exists $rh->{hasWorktree}) {
          my $nhw = $req_bool->($rh->{hasWorktree}, "delegate.hasWorktree");
          fail2("refusing immutable delegate.hasWorktree change") if $nhw != $cur->{hasWorktree}[1];
        }
        for my $mut (qw(link canonicalWorktreePath branch headSha)) {
          next unless exists $rh->{$mut};
          my $nv = $req_str->($rh->{$mut}, "delegate.$mut");
          $merged{$mut} = $S->($nv) if length($nv) || $mut eq "link";
        }
        for my $req_enum (qw(terminalState disposition)) {
          next unless exists $rh->{$req_enum};
          my $nv = $req_str->($rh->{$req_enum}, "delegate.$req_enum");
          $merged{$req_enum} = $S->($nv);
        }
        my $m_ast = $O->(\%merged);
        $validate_delegate_ast->($m_ast, "delegate");
        $list->[$idx] = $m_ast;
      } else {
        # Brand new insert: fill optional strings with "" if omitted, require core fields.
        my %full = %$rh;
        for my $opt (qw(clientRequestId taskId childThreadId link canonicalWorktreePath branch headSha)) {
          $full{$opt} = $S->("") unless exists $full{$opt};
        }
        my $n_ast = $O->(\%full);
        $validate_delegate_ast->($n_ast, "delegate");
        push @$list, $n_ast;
      }
      my $cur_rev = int($ast->[1]{testGate}[1]{revision}[1]);
      $ast->[1]{testGate}[1]{revision} = $N->($cur_rev + 1);
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      my $stored = $list->[$idx][1];
      $copy_visual_marker->($st_file, $ast->[1]{gitCommonDir}[1], $stored->{canonicalWorktreePath}[1]) if $stored->{hasWorktree}[1];
      $commit_ast_atomically->($st_file, $ast);
      print "DELEGATE_COUNT=" . scalar(@$list) . "\n";
      exit 0;
    }

    if ($op eq "upsert-replay") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my $rec_ast = $read_typed_file->($in_file, "replay record");
      fail2("replay record must be a JSON object") unless $rec_ast->[0] eq "obj";
      my %full = %{$rec_ast->[1]};
      for my $opt (qw(branch headSha)) { $full{$opt} = $S->("") unless exists $full{$opt}; }
      my $n_ast = $O->(\%full);
      $validate_replay_ast->($n_ast, "replay");
      my $path = $n_ast->[1]{canonicalWorktreePath}[1];
      my $list = $ast->[1]{ownership}[1]{replaySlots}[1];
      my $idx = -1;
      for my $i (0 .. $#$list) { if ($list->[$i][1]{canonicalWorktreePath}[1] eq $path) { $idx = $i; last; } }
      if ($idx >= 0) { $list->[$idx] = $n_ast; } else { push @$list, $n_ast; }
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $copy_visual_marker->($st_file, $ast->[1]{gitCommonDir}[1], $path);
      $commit_ast_atomically->($st_file, $ast);
      print "REPLAY_SLOT_COUNT=" . scalar(@$list) . "\n";
      exit 0;
    }

    if ($op eq "upsert-simulator") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my $rec_ast = $read_typed_file->($in_file, "simulator record");
      fail2("simulator record must be a JSON object") unless $rec_ast->[0] eq "obj";
      my $rh = $rec_ast->[1];
      my %sk = map { $_ => 1 } qw(udid hostId origin openedInDevicePanel disposition);
      for my $k (keys %$rh) { fail2("unknown simulator field '\''$k'\''") unless $sk{$k}; }
      my $udid = $req_nonempty_str->($rh->{udid}, "simulator.udid");
      my $hid  = $req_nonempty_str->($rh->{hostId}, "simulator.hostId");
      my $list = $ast->[1]{ownership}[1]{simulators}[1];
      my $idx = -1;
      for my $i (0 .. $#$list) {
        if ($list->[$i][1]{hostId}[1] eq $hid && $list->[$i][1]{udid}[1] eq $udid) { $idx = $i; last; }
      }
      if ($idx >= 0) {
        my $cur = $list->[$idx][1];
        my %merged = %$cur;
        if (exists $rh->{origin}) {
          my $no = $req_str->($rh->{origin}, "simulator.origin");
          fail2("refusing immutable simulator.origin change") if $no ne $cur->{origin}[1];
        }
        $merged{openedInDevicePanel} = $rh->{openedInDevicePanel} if exists $rh->{openedInDevicePanel};
        $merged{disposition}         = $rh->{disposition}         if exists $rh->{disposition};
        my $m_ast = $O->(\%merged);
        $validate_sim_ast->($m_ast, "simulator");
        $list->[$idx] = $m_ast;
      } else {
        $validate_sim_ast->($rec_ast, "simulator");
        push @$list, $rec_ast;
      }
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $commit_ast_atomically->($st_file, $ast);
      print "SIMULATOR_COUNT=" . scalar(@$list) . "\n";
      exit 0;
    }

    if ($op eq "upsert-build-output") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $now, $mode, $exp_created, $exp_id) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      my $rec_ast = $read_typed_file->($in_file, "build output record");
      $validate_bo_ast->($rec_ast, "buildOutput");
      my $rec = $rec_ast->[1];
      # Stored rows of an older version may be relative and stay readable.
      fail2("buildOutput.path must be absolute") unless $rec->{path}[1] =~ m{\A/};
      fail2("buildOutput.source is written only by the hook") if exists $rec->{source};
      my $wants_active = $rec->{disposition}[1] eq "active";
      fail2("--reopen requires the disposition active") if $mode eq "reopen" && !$wants_active;
      $check_expected_state->($st_file, $ast, $exp_created, $exp_id) if length($exp_created);

      my $list = $ast->[1]{ownership}[1]{buildOutputs}[1];
      my $path = $canonical->($rec->{path}[1], $wt);
      my $own_id = exists $ast->[1]{buildRootId} ? $ast->[1]{buildRootId}[1] : "";
      my $root_id = $build_root_of->($path);
      my $foreign = defined($root_id) && !(length($own_id) && $root_id eq $own_id);
      my @match = grep { $canonical->($list->[$_][1]{path}[1], $wt) eq $path } 0 .. $#$list;
      my $done = sub {
        my ($result) = @_;
        if ($result ne "unchanged" && $result ne "preserved") {
          $ast->[1]{updatedAt} = $S->($now);
          $validate_state_ast->($ast);
          $commit_ast_atomically->($st_file, $ast);
        }
        print "BUILD_OUTPUT_COUNT=" . scalar(@$list) . "\nBUILD_OUTPUT_RESULT=$result\n";
        exit 0;
      };
      if (!@match) {
        fail2("the path belongs to another managed build root") if $foreign;
        $rec->{source} = $S->("hook") if $mode eq "if-absent";
        push @$list, $rec_ast;
        $done->("added");
      }
      $done->("unchanged") if $mode eq "if-absent";
      # A state of an older version can have several rows for one path. Each gets the change by the same rules.
      my @rows = map { $list->[$_][1] } @match;
      fail2("evidence never becomes cache")
        if exists $rec->{class} && $rec->{class}[1] eq "cache"
          && grep { exists $_->{class} && $_->{class}[1] eq "evidence" } @rows;
      fail2("a row outside the current managed build root is never reopened")
        if $foreign && $mode eq "reopen" && grep { $_->{disposition}[1] ne "active" } @rows;
      my %seen;
      for my $cur (@rows) {
        my $reopened = $wants_active && $cur->{disposition}[1] ne "active";
        if ($reopened && $mode ne "reopen") { $seen{preserved} = 1; next; }
        my @changed = grep { exists $rec->{$_} && (!exists $cur->{$_} || $cur->{$_}[1] ne $rec->{$_}[1]) }
          qw(kind class platform role);
        next if !@changed && $cur->{disposition}[1] eq $rec->{disposition}[1];
        $cur->{$_} = $rec->{$_} for @changed, "disposition";
        # A row stays a pure observation only while nobody has decided anything about it but its disposition.
        delete $cur->{source} if @changed || $reopened;
        $seen{$reopened ? "reopened" : "updated"} = 1;
      }
      $done->((grep { $seen{$_} } qw(reopened updated preserved))[0] || "unchanged");
    }

    if ($op eq "ensure-build-root-id") {
      my ($st_file, $wt_raw, $branch_raw, $now, $exp_created, $exp_id, $retired) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, 0);
      $check_expected_state->($st_file, $ast, $exp_created, $exp_id);
      if ($exp_id eq "none" || length($retired)) {
        if (length($retired)) {
          # build-root --renew: the old root stays registered, so the settlement asks what happened to it.
          # The root itself stays as it is spelled, because it can be a symlink that nobody trusts any more.
          my ($folder, $name) = $retired =~ m{\A(.*)/([^/]+)/*\z}s;
          fail2("--retire must be an absolute path") unless defined $name;
          my $path = $canonical->($dec_utf8->($folder), "/") . "/$name";
          my $target = $canonical->($dec_utf8->($path), "/");
          fail2("--retire must name the managed build root of this state")
            unless ($build_root_of->($path) || "") eq $exp_id && $path =~ m{/\Q$exp_id\E\z};
          my $list = $ast->[1]{ownership}[1]{buildOutputs}[1];
          push @$list, $O->({ path => $S->($dec_utf8->($path)), kind => $S->("other"), disposition => $S->("active") })
            if lstat($path) && !grep { $canonical->($_->[1]{path}[1], $wt) eq $target } @$list;
        }
        $ast->[1]{buildRootId} = $new_build_root_id->();
        $ast->[1]{updatedAt} = $S->($now);
        $validate_state_ast->($ast);
        $commit_ast_atomically->($st_file, $ast);
      }
      print "BUILD_ROOT_ID=$ast->[1]{buildRootId}[1]\n";
      exit 0;
    }

    if ($op eq "compute-red-tree") {
      my ($wt, $rev, $mode, $src) = @ARGV;
      my @raw_paths;
      if ($mode eq "null-file") {
        fail2("refusing symlink $src") if -l $src;
        sysopen(my $fh, $src, O_RDONLY | $O_NOFOLLOW) or fail2("cannot open $src: $!");
        binmode($fh, ":raw");
        local $/ = "\0";
        while (defined(my $p = <$fh>)) { chomp $p; push @raw_paths, $p if length($p); }
        close $fh;
      } elsif ($mode eq "line-file") {
        fail2("refusing symlink $src") if -l $src;
        sysopen(my $fh, $src, O_RDONLY | $O_NOFOLLOW) or fail2("cannot open $src: $!");
        binmode($fh, ":raw");
        while (defined(my $p = <$fh>)) {
          $p =~ s/\r?\n\z//;
          push @raw_paths, $p if length($p);
        }
        close $fh;
      } else {
        # comma-separated raw bytes (preserving internal/leading/trailing spaces)
        for my $p (split /,/, $src, -1) { push @raw_paths, $p if length($p); }
      }
      my ($hash, $cnt, $miss) = $compute_red_tree_bytes->($wt, $rev, \@raw_paths);
      print "RED_INPUT_TREE=$hash\nPATH_COUNT=$cnt\nMISSING_COUNT=$miss\n";
      exit 0;
    }

    if ($op eq "record-calibration") {
      my ($st_file, $in_file, $wt_raw, $branch_raw, $head_sha, $now, $gated) = @ARGV;
      my ($wt_u, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $wt = $wt_raw;
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt_u, $branch, 0);
      my $cal_ast = $read_typed_file->($in_file, "calibration payload");
      fail2("calibration payload must be a JSON object") unless $cal_ast->[0] eq "obj";
      my $ch = $cal_ast->[1];
      my %ck = map { $_ => 1 } qw(status taskDir planDocRef planCommitSha implementedSha changedFiles keyContracts testCommand expectedTestIds verifiedTests redToGreenEvidence alignmentSummary minorAdjustments crFocusNotes);
      for my $k (keys %$ch) { fail2("unknown calibration field '\''$k'\''") unless $ck{$k}; }
      my $st = $req_str->($ch->{status}, "calibration.status");
      fail2("calibration.status must be passed, passed-with-notes, or blocked-replan-required")
        unless $st eq "passed" || $st eq "passed-with-notes" || $st eq "blocked-replan-required";
      my $summary = $req_str->($ch->{alignmentSummary}, "calibration.alignmentSummary");
      fail2("calibration.alignmentSummary must be non-blank") unless $summary =~ /\S/;
      my $isha = exists $ch->{implementedSha} ? $req_sha_or_empty->($ch->{implementedSha}, "calibration.implementedSha") : $head_sha;

      my $tm = $ast->[1]{taskMeta}[1];
      my $ms = $ast->[1]{mergeState}[1];
      my $ow = $ast->[1]{ownership}[1];
      my $cur_stage = $ast->[1]{stage}[1];
      my $tier = $tm->{workflowTier}[1];
      my $has_trellis = $tm->{hasTrellis}[1];
      my $tdir = exists $ch->{taskDir} ? $req_str->($ch->{taskDir}, "calibration.taskDir") : $tm->{taskDir}[1];
      my $pdoc = exists $ch->{planDocRef} ? $req_str->($ch->{planDocRef}, "calibration.planDocRef") : $tm->{planDocRef}[1];
      my $psha = exists $ch->{planCommitSha} ? $req_sha_or_empty->($ch->{planCommitSha}, "calibration.planCommitSha") : $tm->{planCommitSha}[1];
      my $r2g  = exists $ch->{redToGreenEvidence} ? $req_str->($ch->{redToGreenEvidence}, "calibration.redToGreenEvidence") : "";

      if ($st eq "passed" || $st eq "passed-with-notes") {
        fail2("cannot record passing calibration while stage is '\''$cur_stage'\'' (must enter stage2-implementing first)")
          if $cur_stage eq "stage1-planning" || $cur_stage eq "cleaned-up";
        fail2("implementationAuthorized must be true before recording passing calibration")
          unless $tm->{implementationAuthorized}[1];
        fail2("taskMeta.modelConfig.HOST is required before recording passing calibration")
          unless exists $tm->{modelConfig}[1]{HOST} && $tm->{modelConfig}[1]{HOST}[0] eq "obj" && scalar(keys %{$tm->{modelConfig}[1]{HOST}[1]}) > 0;
        fail2("cannot record passing calibration while mergeState.activeMergeIntent is open")
          if $ms->{activeMergeIntent}[0] ne "null";
        my $active_del = scalar(grep { $_->[1]{terminalState}[1] eq "active" } @{$ow->{allDelegates}[1]});
        fail2("cannot record passing calibration while $active_del active delegate(s) remain")
          if $active_del > 0;
        if (exists $ast->[1]{testGate}) {
          fail2("cannot record passing calibration while testGate.activeRun is still in progress")
            if $ast->[1]{testGate}[1]{activeRun}[0] ne "null";
          fail2("cannot record passing calibration while testGate.pendingFailureDiagnosis is unresolved (run t3-test-gate.py record-failure-cause)")
            if $ast->[1]{testGate}[1]{pendingFailureDiagnosis}[0] ne "null";
          my @code_defects = grep { $_->[1]{headSha}[1] eq $head_sha && $CODE_DEFECT_CAUSE{$_->[1]{causeCategory}[1]} } @{$ast->[1]{testGate}[1]{failureHistory}[1]};
          if (@code_defects) {
            fail2("cannot record passing calibration on HEAD ($head_sha) with diagnosed code-defect failure ($code_defects[0][1]{causeCategory}[1]); commit a fix first");
          }
        }
        fail2("calibration.taskDir ($tdir) must match taskMeta.taskDir ($tm->{taskDir}[1])")
          if $tdir ne $tm->{taskDir}[1];
        fail2("calibration.planDocRef ($pdoc) must match taskMeta.planDocRef ($tm->{planDocRef}[1])")
          if $pdoc ne $tm->{planDocRef}[1];
        fail2("calibration.planCommitSha ($psha) must match taskMeta.planCommitSha ($tm->{planCommitSha}[1])")
          if $psha ne $tm->{planCommitSha}[1];
        fail2("calibration.implementedSha ($isha) must match current HEAD ($head_sha)")
          unless length($isha) && $isha eq $head_sha;
        my $vtests = $req_str_arr->($ch->{verifiedTests}, "calibration.verifiedTests");
        fail2("calibration.verifiedTests must contain at least one non-blank entry") unless @$vtests > 0;
        for my $i (0 .. $#$vtests) {
          fail2("calibration.verifiedTests[$i] must not be blank") unless $vtests->[$i] =~ /\S/;
        }
        if ($has_trellis && $tier ne "small-direct") {
          fail2("Trellis task calibration requires non-empty taskDir") unless length($tdir);
          fail2("Trellis task calibration requires non-empty planCommitSha") unless length($psha);
          my ($rc_anc) = $run_git_raw->($wt, "merge-base", "--is-ancestor", $psha, $head_sha);
          fail2("planCommitSha ($psha) is not an ancestor of HEAD ($head_sha)") if $rc_anc != 0;
        } elsif (!$has_trellis && $tier ne "small-direct") {
          fail2("non-Trellis task calibration requires planDocRef or planCommitSha")
            unless length($pdoc) || length($psha);
          if (length($psha)) {
            my ($rc_anc) = $run_git_raw->($wt, "merge-base", "--is-ancestor", $psha, $head_sha);
            fail2("planCommitSha ($psha) is not an ancestor of HEAD ($head_sha)") if $rc_anc != 0;
          }
        }
        if ($tier eq "tdd") {
          my $csha = $ms->{contractSha}[1];
          fail2("TDD calibration requires non-empty mergeState.contractSha") unless length($csha);
          my ($rc_c) = $run_git_raw->($wt, "merge-base", "--is-ancestor", $csha, $head_sha);
          fail2("TDD mergeState.contractSha ($csha) is not a valid ancestor commit of HEAD ($head_sha)") if $rc_c != 0;
          fail2("TDD calibration requires non-empty mergeState.lastRedInputTree") unless length($ms->{lastRedInputTree}[1]);
          my $rpaths = $req_str_arr->($ms->{lastRedInputPaths}, "mergeState.lastRedInputPaths");
          fail2("TDD calibration requires non-empty mergeState.lastRedInputPaths") unless @$rpaths > 0;
          fail2("TDD calibration requires non-blank redToGreenEvidence") unless $r2g =~ /\S/;
          my @raw_rp = map { Encode::encode("UTF-8", $_) } @$rpaths;
          my ($live_tree) = $compute_red_tree_bytes->($wt, $head_sha, \@raw_rp);
          fail2("mergeState.lastRedInputTree does not match current HEAD (run Step 5.2 replay before calibration)")
            if $live_tree ne $ms->{lastRedInputTree}[1];
        }
      }

      my $pc = $ast->[1]{planCalibration}[1];
      $pc->{status}             = $S->($st);
      $pc->{taskDir}            = $S->($tdir);
      $pc->{planDocRef}         = $S->($pdoc);
      $pc->{planCommitSha}      = $S->($psha);
      $pc->{implementedSha}     = $S->($isha);
      $pc->{calibratedAt}       = $S->($now);
      $pc->{changedFiles}       = exists $ch->{changedFiles}    ? $ch->{changedFiles}    : $A->([]);
      $pc->{keyContracts}       = exists $ch->{keyContracts}    ? $ch->{keyContracts}    : $A->([]);
      $pc->{testCommand}        = exists $ch->{testCommand}     ? $ch->{testCommand}     : $tm->{testCommand};
      $pc->{expectedTestIds}    = exists $ch->{expectedTestIds} ? $ch->{expectedTestIds} : $tm->{expectedTestIds};
      $pc->{verifiedTests}      = exists $ch->{verifiedTests}   ? $ch->{verifiedTests}   : $A->([]);
      $pc->{redToGreenEvidence} = $S->($r2g);
      $pc->{alignmentSummary}   = $S->($summary);
      $pc->{minorAdjustments}   = exists $ch->{minorAdjustments} ? $ch->{minorAdjustments} : $A->([]);
      $pc->{crFocusNotes}       = exists $ch->{crFocusNotes}     ? $ch->{crFocusNotes}     : $A->([]);
      if ($st eq "passed" || $st eq "passed-with-notes") {
        # recover() treats Stage 3 in stage2-calibrated as not started, so a gated task keeps its stage.
        $ast->[1]{stage} = $S->("stage2-calibrated") unless $gated eq "1" && $cur_stage eq "stage3-cr-pr";
        $ast->[1]{mergeState}[1]{lastVerifiedStage} = $S->("calibrated");
        $ast->[1]{testGate} = $default_test_gate_ast->() unless exists $ast->[1]{testGate};
        my $cur_rev = int($ast->[1]{testGate}[1]{revision}[1]);
        $ast->[1]{testGate}[1]{revision} = $N->($cur_rev + 1);
        $ast->[1]{testGate}[1]{scope} = $S->("focused-only");
        $ast->[1]{testGate}[1]{lease} = $NULL->();
        $ast->[1]{testGate}[1]{activeRun} = $NULL->();
      }
      $ast->[1]{updatedAt} = $S->($now);
      $validate_state_ast->($ast);
      $commit_ast_atomically->($st_file, $ast);
      print "CALIBRATION_STATUS=$st\nIMPLEMENTED_SHA=$isha\nSTAGE=$ast->[1]{stage}[1]\n";
      exit 0;
    }

    if ($op eq "show") {
      my ($st_file, $section, $summary, $wt_raw, $branch_raw, $allow_bm) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, $allow_bm);
      my $plain = $ast_to_plain->($ast);
      if ($summary eq "1") {
        my $ow = $plain->{ownership};
        my $active_del = scalar(grep { $_->{terminalState} eq "active" } @{$ow->{allDelegates}});
        my $wt_del     = scalar(grep { $_->{hasWorktree} } @{$ow->{allDelegates}});
        out_line("STATE_EXISTS=1");
        out_line("TASK_BRANCH=$plain->{taskBranch}");
        out_line("STAGE=$plain->{stage}");
        out_line("TARGET_BRANCH=$plain->{taskMeta}{targetBranch}");
        out_line("BASE_REF=$plain->{taskMeta}{baseRef}");
        out_line("EXPECTED_BASE_SHA=$plain->{taskMeta}{expectedBaseSha}");
        out_line("PLAN_COMMIT_SHA=$plain->{taskMeta}{planCommitSha}");
        out_line("TASK_DIR=$plain->{taskMeta}{taskDir}");
        out_line("PLAN_DOC_REF=$plain->{taskMeta}{planDocRef}");
        out_line("WORKFLOW_TIER=$plain->{taskMeta}{workflowTier}");
        out_line("IMPLEMENTATION_AUTHORIZED=" . ($plain->{taskMeta}{implementationAuthorized} ? 1 : 0));
        out_line("PUBLISH_AUTHORIZED=" . ($plain->{taskMeta}{publishAuthorized} ? 1 : 0));
        out_line("CONTRACT_SHA=$plain->{mergeState}{contractSha}");
        out_line("POST_RED_HEAD=$plain->{mergeState}{postRedHead}");
        out_line("POST_RED_HEAD_STATUS=$plain->{mergeState}{postRedHeadStatus}");
        out_line("POST_BLUE_HEAD=$plain->{mergeState}{postBlueHead}");
        out_line("POST_BLUE_HEAD_STATUS=$plain->{mergeState}{postBlueHeadStatus}");
        out_line("LAST_VERIFIED_STAGE=$plain->{mergeState}{lastVerifiedStage}");
        out_line("LAST_RED_INPUT_TREE=$plain->{mergeState}{lastRedInputTree}");
        out_line("HAS_ACTIVE_MERGE_INTENT=" . (defined($plain->{mergeState}{activeMergeIntent}) ? 1 : 0));
        out_line("CALIBRATION_STATUS=$plain->{planCalibration}{status}");
        out_line("IMPLEMENTED_SHA=$plain->{planCalibration}{implementedSha}");
        out_line("DELEGATE_COUNT=" . scalar(@{$ow->{allDelegates}}));
        out_line("ACTIVE_DELEGATE_COUNT=$active_del");
        out_line("WORKTREE_DELEGATE_COUNT=$wt_del");
        out_line("REPLAY_SLOT_COUNT=" . scalar(@{$ow->{replaySlots}}));
        out_line("SIMULATOR_COUNT=" . scalar(@{$ow->{simulators}}));
        out_line("BUILD_OUTPUT_COUNT=" . scalar(@{$ow->{buildOutputs}}));
        my $tg = $plain->{testGate};
        out_line("TEST_GATE_SCOPE=$tg->{scope}");
        out_line("TEST_GATE_BLOCKED_COUNT=$tg->{blockedCount}");
        out_line("TEST_GATE_PENDING_DIAGNOSIS=" . (defined($tg->{pendingFailureDiagnosis}) ? 1 : 0));
        out_line("TEST_GATE_VERIFIED_FULL_COUNT=" . scalar(@{$tg->{verifiedFullRuns}}));
        exit 0;
      }
      if (length $section) {
        fail2("unknown section '\''$section'\''") unless exists $plain->{$section};
        print STDOUT $J->encode($plain->{$section});
      } else {
        print STDOUT $J->encode($plain);
      }
      exit 0;
    }

    # Single-snapshot, locked, pinned-HEAD check-stage-ready (zero split-read race!)
    if ($op eq "check-ready") {
      my ($st_file, $for_stage, $wt_raw, $branch_raw, $visual_raw) = @ARGV;
      my ($wt_u, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $wt = $wt_raw;
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt_u, $branch, 0);
      my $plain = $ast_to_plain->($ast);

      my ($rc_h, $head_sha) = $run_git_raw->($wt, "rev-parse", "--verify", "HEAD");
      $head_sha =~ s/\s+//g;
      fail2("cannot resolve HEAD") if $rc_h != 0 || $head_sha !~ /\A[0-9a-f]{40,64}\z/;
      my ($rc_st, $porc) = $run_git_raw->($wt, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none");
      fail2("git status failed") if $rc_st != 0;
      my $tree_clean = length($porc) ? 0 : 1;

      my @errs = length($visual_raw) ? ($dec_utf8->($visual_raw)) : ();
      my $tm = $plain->{taskMeta};
      my $ms = $plain->{mergeState};
      my $pc = $plain->{planCalibration};
      my $ow = $plain->{ownership};
      my $active_del = scalar(grep { $_->{terminalState} eq "active" } @{$ow->{allDelegates}});
      my $has_ami    = defined($ms->{activeMergeIntent}) ? 1 : 0;
      my $replay_needed = 0;

      my $check_stage2_prereqs = sub {
        push @errs, "implementationAuthorized is false" unless $tm->{implementationAuthorized};
        push @errs, "modelConfig.HOST is missing" unless ref($tm->{modelConfig}{HOST}) eq "HASH" && scalar(keys %{$tm->{modelConfig}{HOST}}) > 0;
        if ($tm->{hasTrellis} && $tm->{workflowTier} ne "small-direct") {
          push @errs, "taskMeta.taskDir is empty" unless length($tm->{taskDir});
          if (!length($tm->{planCommitSha})) {
            push @errs, "taskMeta.planCommitSha is empty";
          } else {
            my ($rc_a) = $run_git_raw->($wt, "merge-base", "--is-ancestor", $tm->{planCommitSha}, $head_sha);
            push @errs, "taskMeta.planCommitSha ($tm->{planCommitSha}) is not an ancestor of HEAD ($head_sha)" if $rc_a != 0;
          }
        } elsif (!$tm->{hasTrellis} && $tm->{workflowTier} ne "small-direct") {
          push @errs, "taskMeta.planDocRef or planCommitSha is required for non-Trellis tasks"
            unless length($tm->{planDocRef}) || length($tm->{planCommitSha});
          if (length($tm->{planCommitSha})) {
            my ($rc_a) = $run_git_raw->($wt, "merge-base", "--is-ancestor", $tm->{planCommitSha}, $head_sha);
            push @errs, "taskMeta.planCommitSha ($tm->{planCommitSha}) is not an ancestor of HEAD ($head_sha)" if $rc_a != 0;
          }
        }
      };

      if ($for_stage eq "stage2") {
        push @errs, "working tree is not clean" unless $tree_clean;
        $check_stage2_prereqs->();
      } elsif ($for_stage eq "stage3") {
        push @errs, "working tree is not clean" unless $tree_clean;
        push @errs, "stage '\''$plain->{stage}'\'' is not eligible for stage3 (must be stage2-calibrated, stage3-cr-pr, or completed)"
          unless $plain->{stage} eq "stage2-calibrated" || $plain->{stage} eq "stage3-cr-pr" || $plain->{stage} eq "completed";
        $check_stage2_prereqs->();
        push @errs, "activeMergeIntent is still open" if $has_ami;
        push @errs, "active non-terminal delegates remain ($active_del)" if $active_del > 0;
        if (defined($plain->{testGate}{activeRun})) {
          push @errs, "final-gate test run is still in progress (activeRun)";
        }
        if (defined($plain->{testGate}{pendingFailureDiagnosis})) {
          push @errs, "unresolved final test failure diagnosis required (run t3-test-gate.py record-failure-cause)";
        }
        my @code_defects = grep { $_->{headSha} eq $head_sha && $CODE_DEFECT_CAUSE{$_->{causeCategory}} } @{$plain->{testGate}{failureHistory}};
        if (@code_defects) {
          push @errs, "diagnosed final test code defect on current HEAD ($code_defects[0]{causeCategory}) requires a new commit";
        }
        my $cst = $pc->{status};
        push @errs, "planCalibration.status is '\''$cst'\'' (must be passed or passed-with-notes)"
          unless $cst eq "passed" || $cst eq "passed-with-notes";
        push @errs, "planCalibration.implementedSha ($pc->{implementedSha}) != current HEAD ($head_sha)"
          unless length($pc->{implementedSha}) && $pc->{implementedSha} eq $head_sha;
        push @errs, "planCalibration.taskDir ($pc->{taskDir}) != taskMeta.taskDir ($tm->{taskDir})"
          if $pc->{taskDir} ne $tm->{taskDir};
        push @errs, "planCalibration.planDocRef ($pc->{planDocRef}) != taskMeta.planDocRef ($tm->{planDocRef})"
          if $pc->{planDocRef} ne $tm->{planDocRef};
        push @errs, "planCalibration.planCommitSha ($pc->{planCommitSha}) != taskMeta.planCommitSha ($tm->{planCommitSha})"
          if $pc->{planCommitSha} ne $tm->{planCommitSha};
        my @nonblank_vt = grep { /\S/ } @{$pc->{verifiedTests}};
        push @errs, "planCalibration.verifiedTests has no non-blank entries" unless @nonblank_vt > 0;
        if ($tm->{workflowTier} eq "tdd") {
          if (!length($ms->{contractSha})) {
            push @errs, "TDD stage3 requires non-empty mergeState.contractSha";
          } else {
            my ($rc_c) = $run_git_raw->($wt, "merge-base", "--is-ancestor", $ms->{contractSha}, $head_sha);
            push @errs, "TDD mergeState.contractSha ($ms->{contractSha}) is not a valid ancestor commit of HEAD ($head_sha)" if $rc_c != 0;
          }
          push @errs, "TDD stage3 requires non-blank planCalibration.redToGreenEvidence" unless $pc->{redToGreenEvidence} =~ /\S/;
          my @rpaths = @{$ms->{lastRedInputPaths}};
          if (!@rpaths || !length($ms->{lastRedInputTree})) {
            $replay_needed = 1;
            push @errs, "TDD stage3 requires mergeState.lastRedInputPaths and lastRedInputTree";
          } else {
            my @raw_rp = map { Encode::encode("UTF-8", $_) } @rpaths;
            my ($live_tree) = $compute_red_tree_bytes->($wt, $head_sha, \@raw_rp);
            if ($live_tree ne $ms->{lastRedInputTree}) {
              $replay_needed = 1;
              push @errs, "lastRedInputTree mismatch against HEAD (Step 5.2 contract-stub replay required before Stage 3)";
            }
          }
        }
      } elsif ($for_stage eq "cleanup") {
        push @errs, "activeMergeIntent is still open" if $has_ami;
        push @errs, "active non-terminal delegates remain ($active_del)" if $active_del > 0;
        if (defined($plain->{testGate}{activeRun})) {
          push @errs, "final-gate test run is still in progress (activeRun)";
        }
        if (defined($plain->{testGate}{pendingFailureDiagnosis})) {
          push @errs, "unresolved final test failure diagnosis required (run t3-test-gate.py record-failure-cause)";
        }
        my @code_defects = grep { $_->{headSha} eq $head_sha && $CODE_DEFECT_CAUSE{$_->{causeCategory}} } @{$plain->{testGate}{failureHistory}};
        if (@code_defects) {
          push @errs, "diagnosed final test code defect on current HEAD ($code_defects[0]{causeCategory}) requires a new commit";
        }
      } else {
        fail2("unknown --for stage '\''$for_stage'\''");
      }

      my $ready = @errs ? 0 : 1;
      out_line("READY=$ready");
      out_line("FOR=$for_stage");
      out_line("STATE_EXISTS=1");
      out_line("STAGE=$plain->{stage}");
      out_line("HEAD=$head_sha");
      out_line("REPLAY_NEEDED=$replay_needed") if $for_stage eq "stage3";
      out_line("DELEGATE_COUNT=" . scalar(@{$ow->{allDelegates}}));
      out_line("ACTIVE_DELEGATE_COUNT=$active_del");
      out_line("REPLAY_SLOT_COUNT=" . scalar(@{$ow->{replaySlots}}));
      out_line("SIMULATOR_COUNT=" . scalar(@{$ow->{simulators}}));
      out_line("BUILD_OUTPUT_COUNT=" . scalar(@{$ow->{buildOutputs}}));
      out_line("POST_RED_HEAD=$ms->{postRedHead}");
      out_line("POST_RED_HEAD_STATUS=$ms->{postRedHeadStatus}");
      out_line("POST_BLUE_HEAD=$ms->{postBlueHead}");
      out_line("POST_BLUE_HEAD_STATUS=$ms->{postBlueHeadStatus}");
      out_line("REASON=$_") for @errs;
      exit($ready ? 0 : 1);
    }

    if ($op eq "check-reset") {
      my ($st_file, $wt_raw, $branch_raw, $force) = @ARGV;
      my ($wt, $branch) = ($dec_utf8->($wt_raw), $dec_utf8->($branch_raw));
      my $ast = $read_typed_file->($st_file, "state");
      $validate_state_ast->($ast);
      $check_identity->($ast, $wt, $branch, $force eq "1" ? 1 : 0);
      if ($force ne "1") {
        fail2("refusing reset while activeMergeIntent is open (pass --force to override)")
          if $ast->[1]{mergeState}[1]{activeMergeIntent}[0] ne "null";
        my $active_del = scalar(grep { $_->[1]{terminalState}[1] eq "active" } @{$ast->[1]{ownership}[1]{allDelegates}[1]});
        fail2("refusing reset while $active_del active delegate(s) remain (pass --force to override)")
          if $active_del > 0;
        # The active run can be the only record of a live process group or of a timeout that nobody has settled yet.
        fail2("refusing reset while testGate.activeRun is not settled (end it with t3-test-gate.py abort-run --kill, or pass --force to override)")
          if exists $ast->[1]{testGate} && $ast->[1]{testGate}[1]{activeRun}[0] ne "null";
      }
      exit 0;
    }

    fail2("unknown internal op $op");
  ' -- "$@"
}

# Sets VISUAL_STATE: none (no marker), released, open or closed, and VISUAL_TEXT for closed.
# Without a marker this is one test and starts nothing. An evaluator that cannot answer keeps the gate closed.
read_visual_gate() {
  VISUAL_STATE=none; VISUAL_TEXT=""
  _vg_marker="$(dirname "$STATE_FILE")/t3-visual-gate.json"
  [ -e "$_vg_marker" ] || [ -L "$_vg_marker" ] || return 0
  VISUAL_TEXT=$(python3 -B "$(dirname "$(self_path)")/t3-visual-gate.py" check --text --phase "$1" 9>&- 2>/dev/null </dev/null)
  case "$VISUAL_TEXT" in
    "visual gate not_required: released;"*) VISUAL_STATE=released; VISUAL_TEXT="" ;;
    "visual gate not_required:"*) VISUAL_STATE=none; VISUAL_TEXT="" ;;
    "visual gate pass:"*|"visual gate waived:"*) VISUAL_STATE=open; VISUAL_TEXT="" ;;
    "visual gate "*) VISUAL_STATE=closed ;;
    *) VISUAL_STATE=closed
       VISUAL_TEXT="visual gate invalid: evaluator_unavailable; next: reinstall t3-workflow, then run t3-visual-gate.py check" ;;
  esac
}

cmd_path() {
  resolve_paths
  printf 'STATE_FILE=%s\nEXISTS=%s\nWORKTREE_ROOT=%s\nTASK_BRANCH=%s\n' \
    "$STATE_FILE" "$([ -f "$STATE_FILE" ] && [ ! -L "$STATE_FILE" ] && echo 1 || echo 0)" "$WORKTREE_ROOT" "$BRANCH"
}

cmd_show() {
  resolve_paths
  section=""; summary=0; allow_bm=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --section) [ $# -ge 2 ] || die "show: --section requires a value"; section="$2"; shift 2 ;;
      --summary) summary=1; shift ;;
      --allow-branch-mismatch) allow_bm=1; shift ;;
      *) die "show: unknown arg $1" ;;
    esac
  done
  check_target_safe "$STATE_FILE"
  if [ ! -f "$STATE_FILE" ]; then
    if [ "$summary" -eq 1 ]; then
      printf 'STATE_EXISTS=0\nSTATE_FILE=%s\n' "$STATE_FILE"
      return 0
    fi
    die "state file does not exist: $STATE_FILE"
  fi
  run_state_perl show "$STATE_FILE" "$section" "$summary" "$WORKTREE_ROOT" "$BRANCH" "$allow_bm"
}

cmd_init() {
  resolve_paths; require_attached_branch
  infile=""; force=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "init: --file requires a path"; infile="$2"; shift 2 ;;
      --force) force=1; shift ;;
      *) die "init: unknown arg $1" ;;
    esac
  done
  check_target_safe "$STATE_FILE"
  if [ -f "$STATE_FILE" ] && [ "$force" -ne 1 ]; then
    die "state file already exists ($STATE_FILE) — use 'patch' or pass --force"
  fi
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-in.XXXXXX") || die "cannot create temp file"
  if [ -n "$infile" ]; then
    read_json_input_to_file "$infile" "" "$in_tmp"
  elif [ ! -t 0 ]; then
    cat > "$in_tmp" || { rm -f "$in_tmp"; die "cannot read stdin"; }
  else
    : > "$in_tmp"
  fi
  # The release rule needs the state that this command replaces.
  read_visual_gate publish
  _marker_state=none
  if [ "$VISUAL_STATE" = released ]; then _marker_state=released
  elif [ "$VISUAL_STATE" != none ]; then _marker_state=gated
  elif [ -e "$_vg_marker" ] || [ -L "$_vg_marker" ]; then _marker_state=active; fi
  run_state_perl init "$in_tmp" "$STATE_FILE" "$WORKTREE_ROOT" "$GIT_COMMON_DIR" "$BRANCH" "$(now_utc)" "$_marker_state"
  rc=$?
  rm -f "$in_tmp"
  [ "$rc" -eq 0 ] || exit "$rc"
  printf 'INITIALIZED=%s\nTASK_BRANCH=%s\n' "$STATE_FILE" "$BRANCH"
}

cmd_patch() {
  resolve_paths; require_attached_branch
  infile=""; inline=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "patch: --file requires a path"; infile="$2"; shift 2 ;;
      --json) [ $# -ge 2 ] || die "patch: --json requires a JSON string"; inline="$2"; shift 2 ;;
      *) die "patch: unknown arg $1" ;;
    esac
  done
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "patch: state file missing ($STATE_FILE) — run init first"
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-patch.XXXXXX") || die "cannot create temp file"
  read_json_input_to_file "$infile" "$inline" "$in_tmp"
  read_visual_gate plan
  run_state_perl patch "$STATE_FILE" "$in_tmp" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)" "$VISUAL_TEXT"
  rc=$?
  rm -f "$in_tmp"
  [ "$rc" -eq 0 ] || exit "$rc"
  printf 'PATCHED=%s\n' "$STATE_FILE"
}

cmd_upsert() {
  op="$1"; shift
  resolve_paths; require_attached_branch
  infile=""; inline=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "$op: --file requires a path"; infile="$2"; shift 2 ;;
      --json) [ $# -ge 2 ] || die "$op: --json requires a JSON string"; inline="$2"; shift 2 ;;
      *) die "$op: unknown arg $1" ;;
    esac
  done
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "$op: state file missing ($STATE_FILE) — run init first"
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-up.XXXXXX") || die "cannot create temp file"
  read_json_input_to_file "$infile" "$inline" "$in_tmp"
  run_state_perl "$op" "$STATE_FILE" "$in_tmp" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)"
  rc=$?
  rm -f "$in_tmp"
  return "$rc"
}

# The two conditions of a write that belongs to one generation of the state.
require_expected_state() {
  [ -n "$2" ] || die "$1: --expect-created-at is required"
  case "$3" in none|[0-9a-f]*) ;; *) die "$1: --expect-build-root-id must be an ID or none" ;; esac
}

cmd_upsert_build_output() {
  op=upsert-build-output
  resolve_paths; require_attached_branch
  infile=""; inline=""; mode="merge"; created=""; root_id=""; is_expecting=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "$op: --file requires a path"; infile="$2"; shift 2 ;;
      --json) [ $# -ge 2 ] || die "$op: --json requires a JSON string"; inline="$2"; shift 2 ;;
      --reopen|--if-absent) [ "$mode" = merge ] || die "$op: pass --reopen or --if-absent once"; mode="${1#--}"; shift ;;
      --expect-created-at) [ $# -ge 2 ] || die "$op: --expect-created-at requires a time"; created="$2"; is_expecting=1; shift 2 ;;
      --expect-build-root-id) [ $# -ge 2 ] || die "$op: --expect-build-root-id requires an ID or none"; root_id="$2"; is_expecting=1; shift 2 ;;
      *) die "$op: unknown arg $1" ;;
    esac
  done
  if [ "$mode" = if-absent ] || [ "$is_expecting" = 1 ]; then
    require_expected_state "$op" "$created" "$root_id"
  fi
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "$op: state file missing ($STATE_FILE) — run init first"
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-up.XXXXXX") || die "cannot create temp file"
  read_json_input_to_file "$infile" "$inline" "$in_tmp"
  run_state_perl "$op" "$STATE_FILE" "$in_tmp" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)" "$mode" "$created" "$root_id"
  rc=$?
  rm -f "$in_tmp"
  return "$rc"
}

cmd_ensure_build_root_id() {
  op=ensure-build-root-id
  resolve_paths; require_attached_branch
  created=""; root_id=""; retired=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --expect-created-at) [ $# -ge 2 ] || die "$op: --expect-created-at requires a time"; created="$2"; shift 2 ;;
      --expect-build-root-id) [ $# -ge 2 ] || die "$op: --expect-build-root-id requires an ID or none"; root_id="$2"; shift 2 ;;
      # Internal option of build-root --renew.
      --retire) [ $# -ge 2 ] && [ -n "$2" ] || die "$op: --retire requires a path"; retired="$2"; shift 2 ;;
      *) die "$op: unknown arg $1" ;;
    esac
  done
  require_expected_state "$op" "$created" "$root_id"
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "$op: state file missing ($STATE_FILE) — run init first"
  run_state_perl "$op" "$STATE_FILE" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)" "$created" "$root_id" "$retired"
}

cmd_update_test_gate() {
  resolve_paths; require_attached_branch
  infile=""; inline=""; exp_rev=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "update-test-gate: --file requires a path"; infile="$2"; shift 2 ;;
      --json) [ $# -ge 2 ] || die "update-test-gate: --json requires a JSON string"; inline="$2"; shift 2 ;;
      --expected-revision) [ $# -ge 2 ] || die "update-test-gate: --expected-revision requires an integer"; exp_rev="$2"; shift 2 ;;
      *) die "update-test-gate: unknown arg $1" ;;
    esac
  done
  [ -n "$exp_rev" ] || die "update-test-gate: --expected-revision is required"
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "update-test-gate: state file missing ($STATE_FILE) — run init first"
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-tg.XXXXXX") || die "cannot create temp file"
  read_json_input_to_file "$infile" "$inline" "$in_tmp"
  run_state_perl update-test-gate "$STATE_FILE" "$in_tmp" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)" "$exp_rev"
  rc=$?
  rm -f "$in_tmp"
  return "$rc"
}

cmd_update_visual_gate() {
  resolve_paths; require_attached_branch
  infile=""; inline=""; exp_rev=""; vop=""; gate_id=""
  while [ $# -gt 0 ]; do
    [ $# -ge 2 ] || die "update-visual-gate: $1 requires a value"
    case "$1" in
      --op) vop="$2" ;;
      --gate-id) gate_id="$2" ;;
      --expected-revision) exp_rev="$2" ;;
      --file) infile="$2" ;;
      --json) inline="$2" ;;
      *) die "update-visual-gate: unknown arg $1" ;;
    esac
    shift 2
  done
  case "$exp_rev" in ''|*[!0-9]*) die "update-visual-gate: --expected-revision requires a non-negative integer" ;; esac
  [ -n "$vop" ] && [ -n "$gate_id" ] || die "update-visual-gate: --op and --gate-id are required"
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "update-visual-gate: state file missing ($STATE_FILE) — run init first"
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-vg.XXXXXX") || die "cannot create temp file"
  read_json_input_to_file "$infile" "$inline" "$in_tmp"
  run_state_perl update-visual-gate "$STATE_FILE" "$in_tmp" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)" "$vop" "$gate_id" "$exp_rev"
  rc=$?
  rm -f "$in_tmp"
  return "$rc"
}

cmd_increment_test_blocked() {
  resolve_paths; require_attached_branch
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "increment-test-blocked: state file missing ($STATE_FILE)"
  run_state_perl increment-test-blocked "$STATE_FILE" "$WORKTREE_ROOT" "$BRANCH" "$(now_utc)"
}

cmd_compute_red_tree() {
  resolve_paths
  pcsv=""; pfile=""; pnull=""; rev="HEAD"
  while [ $# -gt 0 ]; do
    case "$1" in
      --paths) [ $# -ge 2 ] || die "compute-red-tree: --paths requires comma-separated paths"; pcsv="$2"; shift 2 ;;
      --paths-file) [ $# -ge 2 ] || die "compute-red-tree: --paths-file requires a file"; pfile="$2"; shift 2 ;;
      --paths-null-file) [ $# -ge 2 ] || die "compute-red-tree: --paths-null-file requires a file"; pnull="$2"; shift 2 ;;
      --rev) [ $# -ge 2 ] || die "compute-red-tree: --rev requires a git revision"; rev="$2"; shift 2 ;;
      *) die "compute-red-tree: unknown arg $1" ;;
    esac
  done
  cnt=0
  [ -n "$pcsv" ] && cnt=$((cnt + 1))
  [ -n "$pfile" ] && cnt=$((cnt + 1))
  [ -n "$pnull" ] && cnt=$((cnt + 1))
  [ "$cnt" -eq 1 ] || die "compute-red-tree: pass exactly one of --paths, --paths-file, or --paths-null-file"
  rev_sha=$(git rev-parse --verify --quiet "${rev}^{commit}") || die "compute-red-tree: --rev '$rev' does not resolve"
  if [ -n "$pnull" ]; then
    run_state_perl compute-red-tree "$WORKTREE_ROOT" "$rev_sha" "null-file" "$pnull"
  elif [ -n "$pfile" ]; then
    run_state_perl compute-red-tree "$WORKTREE_ROOT" "$rev_sha" "line-file" "$pfile"
  else
    run_state_perl compute-red-tree "$WORKTREE_ROOT" "$rev_sha" "csv" "$pcsv"
  fi
}

cmd_record_calibration() {
  resolve_paths; require_attached_branch
  infile=""; inline=""; allow_dirty=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --file) [ $# -ge 2 ] || die "record-calibration: --file requires a path"; infile="$2"; shift 2 ;;
      --json) [ $# -ge 2 ] || die "record-calibration: --json requires a JSON string"; inline="$2"; shift 2 ;;
      --allow-dirty) allow_dirty=1; shift ;;
      *) die "record-calibration: unknown arg $1" ;;
    esac
  done
  check_target_safe "$STATE_FILE"
  [ -f "$STATE_FILE" ] || die "record-calibration: state file missing ($STATE_FILE) — run init first"
  if [ "$allow_dirty" -ne 1 ]; then
    porc=$(git status --porcelain=v1 --untracked-files=all --ignore-submodules=none 2>/dev/null) || die "record-calibration: git status failed"
    [ -z "$porc" ] || die "record-calibration: working tree must be clean before recording calibration (commit first or pass --allow-dirty)"
  fi
  head_sha=$(git rev-parse HEAD) || die "record-calibration: cannot resolve HEAD"
  in_tmp=$(mktemp "${TMPDIR:-/tmp}/t3wf-cal.XXXXXX") || die "cannot create temp file"
  read_json_input_to_file "$infile" "$inline" "$in_tmp"
  read_visual_gate publish
  _gated=0
  case "$VISUAL_STATE" in open|closed) _gated=1 ;; esac
  run_state_perl record-calibration "$STATE_FILE" "$in_tmp" "$WORKTREE_ROOT" "$BRANCH" "$head_sha" "$(now_utc)" "$_gated"
  rc=$?
  rm -f "$in_tmp"
  return "$rc"
}

cmd_check_stage_ready() {
  resolve_paths
  for_stage=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --for) [ $# -ge 2 ] || die "check-stage-ready: --for requires stage2|stage3|cleanup"; for_stage="$2"; shift 2 ;;
      *) die "check-stage-ready: unknown arg $1" ;;
    esac
  done
  case "$for_stage" in stage2|stage3|cleanup) ;; *) die "check-stage-ready: --for must be stage2|stage3|cleanup" ;; esac
  if [ "${T3_WF_UNINIT_FAST_PATH:-0}" = "1" ]; then
    printf 'READY=0\nFOR=%s\nSTATE_EXISTS=0\nREASON=state file missing (%s)\n' "$for_stage" "$STATE_FILE"
    return 1
  fi
  check_target_safe "$STATE_FILE"
  if [ ! -f "$STATE_FILE" ]; then
    printf 'READY=0\nFOR=%s\nSTATE_EXISTS=0\nREASON=state file missing (%s)\n' "$for_stage" "$STATE_FILE"
    return 1
  fi
  VISUAL_TEXT=""
  case "$for_stage" in
    stage2) read_visual_gate plan ;;
    stage3) read_visual_gate publish ;;
  esac
  run_state_perl check-ready "$STATE_FILE" "$for_stage" "$WORKTREE_ROOT" "$BRANCH" "$VISUAL_TEXT"
}

cmd_reset() {
  resolve_paths
  confirm=0; force=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --confirm) confirm=1; shift ;;
      --force) force=1; shift ;;
      *) die "reset: unknown arg $1" ;;
    esac
  done
  [ "$confirm" -eq 1 ] || die "reset: --confirm is required"
  check_target_safe "$STATE_FILE"
  _gate_dir=$(dirname "$STATE_FILE")
  check_target_safe "$_gate_dir/t3-visual-gate.released"
  if [ ! -f "$STATE_FILE" ]; then
    printf 'NOTHING_TO_RESET=1\n'
    return 0
  fi
  run_state_perl check-reset "$STATE_FILE" "$WORKTREE_ROOT" "$BRANCH" "$force" || exit 2
  dest="${STATE_FILE}.archived-$(date -u +%Y%m%dT%H%M%SZ)"
  mv "$STATE_FILE" "$dest" || die "reset: failed archiving $STATE_FILE"
  if [ -e "$_gate_dir/t3-visual-gate.json" ]; then
    printf '%s\n' "$(basename "$dest")" > "$_gate_dir/t3-visual-gate.released" \
      || die "reset: archived $dest, but the visual gate stays closed: run init, then reset again"
  fi
  printf 'ARCHIVED=%s\n' "$dest"
}

sub="${1:-}"
case "$sub" in
  init|patch|upsert-delegate|upsert-replay|upsert-simulator|upsert-build-output|ensure-build-root-id|record-calibration|update-test-gate|update-visual-gate|increment-test-blocked|reset)
    [ -n "${T3_WF_LOCK_HELD:-}" ] || with_state_lock "$@" ;;
  check-stage-ready)
    if [ -z "${T3_WF_LOCK_HELD:-}" ]; then
      resolve_paths
      if [ -e "$LOCK_FILE" ] || [ -L "$LOCK_FILE" ] || [ -e "$STATE_FILE" ] || [ -L "$STATE_FILE" ]; then
        with_state_lock "$@"
      else
        T3_WF_UNINIT_FAST_PATH=1
      fi
    fi ;;
esac
[ $# -gt 0 ] && shift
case "$sub" in
  path)                cmd_path "$@" ;;
  show)                cmd_show "$@" ;;
  init)                cmd_init "$@" ;;
  patch)               cmd_patch "$@" ;;
  upsert-delegate)     cmd_upsert upsert-delegate "$@" ;;
  upsert-replay)       cmd_upsert upsert-replay "$@" ;;
  upsert-simulator)    cmd_upsert upsert-simulator "$@" ;;
  upsert-build-output) cmd_upsert_build_output "$@" ;;
  ensure-build-root-id) cmd_ensure_build_root_id "$@" ;;
  compute-red-tree)    cmd_compute_red_tree "$@" ;;
  record-calibration)     cmd_record_calibration "$@" ;;
  update-test-gate)       cmd_update_test_gate "$@" ;;
  update-visual-gate)     cmd_update_visual_gate "$@" ;;
  increment-test-blocked) cmd_increment_test_blocked "$@" ;;
  check-stage-ready)      cmd_check_stage_ready "$@" ;;
  reset)               cmd_reset "$@" ;;
  ''|-h|--help|help)   sed -n '2,36p' "$0" | sed 's/^# \{0,1\}//' ;;
  *)                   die "unknown subcommand '$sub' (try --help)" ;;
esac
