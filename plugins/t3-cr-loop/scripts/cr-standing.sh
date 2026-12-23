#!/usr/bin/env bash
# cr-standing.sh — standing-rule form of the four ruling commands of t3-cr-loop.
#
#   <accept-risk|downgrade-p1|adjudicate-scope|ack-rules> --standing-decision FILE FP
#       [--base REF] [--ignore-project-config|--use-project-config]
#
# The recommended action of the dossier in FILE supplies every other argument. The command then runs its
# usual checks and stages its files. commit_tx asks the sibling workflow plugin to authorize the action as
# the last step before it publishes the transaction, so no ruling can commit without a receipt.
#
# Sourced by t3-cr-state.sh. Compatible with macOS bash 3.2.

STANDING_COMMAND=""     # Set only while a standing ruling runs. Everything below is inert without it.
STANDING_ACTOR=""       # Unique placeholder in the staged files; authorization replaces it with the real actor.
STANDING_REPORT=""
STANDING_REPLAY_PL='
  use strict; use warnings;
  # The store is one ASCII JSON line: {guards: [round, head, base, skip_p3, head_moves, tree_fp], entries: {digest: {...}}}.
  sub load_replays {
    my ($raw, $guards) = @_;
    return {} unless length $raw;
    my $store = eval { JSON::PP->new->decode($raw) };
    die "the stored standing rulings are damaged\n"
      unless ref $store eq "HASH" && ref $store->{guards} eq "ARRAY" && ref $store->{entries} eq "HASH";
    # Another round or tree: nothing recorded there may replay now. An empty guard never matches.
    return {} if @{$store->{guards}} != @$guards;
    for my $i (0 .. $#$guards) {
      return {} unless length $guards->[$i] && $store->{guards}[$i] eq $guards->[$i];
    }
    return $store->{entries};
  }
'

standing_usage() {
  printf 't3-cr-state: %s: usage: %s --standing-decision FILE FP [--base REF] [--ignore-project-config|--use-project-config] (%s)\n' \
    "$1" "$1" "$2" >&2
  exit 2
}

# Entry point of the four commands, in every form.
run_ruling() {
  _rr_cmd="$1"; shift
  _rr_handler="cmd_${_rr_cmd//-/_}"
  if [ "${1:-}" = "--standing-decision" ]; then
    shift
    open_standing_ruling "$_rr_cmd" "$@" || return 0
    "$_rr_handler" "${STANDING_ARGS[@]}" || return $?
    printf '%s\n' "$STANDING_REPORT"
    return 0
  fi
  if [ "$_rr_cmd" = "ack-rules" ]; then
    # Trailing words are note text there. A misplaced flag must not become a note attributed to a person.
    for _rr_arg in "$@"; do
      case "$_rr_arg" in --standing-decision*) standing_usage "$_rr_cmd" "the flag comes before the fingerprint" ;; esac
    done
  fi
  "$_rr_handler" "$@"
}

# Read the dossier once. Both authority calls get these bytes, so FILE cannot change between them.
read_standing_dossier() {
  perl -MFcntl=:DEFAULT -e '
    my $nofollow = eval { O_NOFOLLOW() } || 0;
    sysopen(my $fh, $ARGV[0], O_RDONLY | O_NONBLOCK | $nofollow) or die "cannot open the dossier: $!\n";
    -f $fh or die "the dossier is not a regular file\n";
    binmode($fh); binmode(STDOUT);
    my $data = "";
    while (1) {
      my $n = sysread($fh, $data, 65536, length $data);
      defined $n or die "cannot read the dossier: $!\n";
      last if !$n;
      die "the dossier is larger than 262144 bytes\n" if length $data > 262144;
    }
    die "the dossier contains a NUL byte\n" if $data =~ /\0/;
    print $data;
  ' -- "$1"
}

standing_authority() {
  printf '%s' "$STANDING_DOSSIER" \
    | python3 -I -B "$HERE/../../t3-workflow/scripts/t3-standing.py" authorize --path cr --file - --repo "$ROOT" \
        --command "$STANDING_COMMAND" --fingerprint "$STANDING_FP" "$@" 9>&-
}

# Print the reason of a refused authority call.
standing_reason() {
  printf '%s' "$1" | perl -MJSON::PP -e '
    local $/; my $r = eval { JSON::PP->new->utf8->decode(scalar <STDIN>) };
    my $text = ref $r eq "HASH" && defined $r->{reason} ? $r->{reason} : "the standing authority failed";
    $text =~ s/\s+/ /g; utf8::encode($text); print $text;
  '
}

# Returns 1 after it has printed the replay of an identical ruling; otherwise STANDING_ARGS holds the
# ordinary arguments of the command. Every refusal exits 1, so the caller asks the user.
open_standing_ruling() {
  _os_cmd="$1"; _os_file="${2:-}"; STANDING_FP="${3:-}"
  [ $# -ge 3 ] || standing_usage "$_os_cmd" "FILE and FP are required"
  case "$_os_file" in ''|--*) standing_usage "$_os_cmd" "FILE is required" ;; esac
  case "$STANDING_FP" in ''|-*) standing_usage "$_os_cmd" "FP is required" ;; esac
  shift 3
  _os_base=""; _os_ign=""
  STANDING_ARGS=("$STANDING_FP")
  while [ $# -gt 0 ]; do
    case "$1" in
      --base)
        [ $# -ge 2 ] && [ -n "$2" ] || standing_usage "$_os_cmd" "--base requires a value"
        _os_base="$2"; STANDING_ARGS[${#STANDING_ARGS[@]}]="$1"; STANDING_ARGS[${#STANDING_ARGS[@]}]="$2"; shift 2 ;;
      --ignore-project-config) _os_ign=1; STANDING_ARGS[${#STANDING_ARGS[@]}]="$1"; shift ;;
      --use-project-config) _os_ign=0; STANDING_ARGS[${#STANDING_ARGS[@]}]="$1"; shift ;;
      *) standing_usage "$_os_cmd" "the dossier supplies everything else, so '$1' is not accepted" ;;
    esac
  done

  STANDING_COMMAND="$_os_cmd"
  # From here on a failed check is a refusal, not wrong usage.
  die() { printf 't3-cr-state: %s\n' "$*" >&2; exit 1; }
  [ -f "$HERE/../../t3-workflow/scripts/t3-standing.py" ] && command -v python3 >/dev/null 2>&1 \
    || die "$_os_cmd: standing decisions need the t3-workflow plugin and python3 — ask the user"
  STANDING_DOSSIER=$(read_standing_dossier "$_os_file") || die "$_os_cmd: unusable dossier"

  resolve_paths; ensure_state; resolve_knobs "$_os_ign"
  # Also guards the replay: a ruling of the previous round must not succeed while a newer round is open.
  [ -z "$ROUND_BLOCKER" ] || die "$_os_cmd: $ROUND_BLOCKER"

  _os_out=$(standing_authority --inspect) || die "$_os_cmd: $(standing_reason "$_os_out")"
  # Normalized text has no line breaks, so one line per value is unambiguous.
  _os_out=$(printf '%s' "$_os_out" | perl -MJSON::PP -e '
    use strict; use warnings;
    local $/; my $r = JSON::PP->new->utf8->decode(scalar <STDIN>);
    my $act = $r->{action};
    my @out = ($r->{actionDigest}, $act->{decision} // $act->{command}, $act->{note} // "");
    for my $pair (["--decision", "decision"], ["--scope-boundary", "scopeBoundary"],
                  ["--evidence", "evidence"], ["--reason", "reason"]) {
      push @out, $pair->[0], $act->{$pair->[1]} if defined $act->{$pair->[1]};
    }
    push @out, ref $act->{classes} ? ("--classes", join(",", @{$act->{classes}})) : "--all" if defined $act->{classes};
    for my $value (@out) {
      die "the action contains a character that the ledger cannot store\n" if $value =~ /[\0\r\n]/;
      utf8::encode($value); print "$value\n";
    }
  ') || die "$_os_cmd: unusable dossier"
  {
    IFS= read -r STANDING_DIGEST; IFS= read -r STANDING_DECISION; IFS= read -r STANDING_NOTE_TEXT
    while IFS= read -r _os_arg; do STANDING_ARGS[${#STANDING_ARGS[@]}]="$_os_arg"; done
  } <<STANDING_EOF
$_os_out
STANDING_EOF
  replay_standing_ruling "$_os_base" && return 1
  STANDING_ACTOR="standing-actor-$$-$RANDOM$RANDOM$RANDOM"
  return 0
}

# Succeeds after printing the original result if this exact action was already ruled on under the same guards.
replay_standing_ruling() {
  _rp_store=$(sget standing_replays)
  [ -n "$_rp_store" ] || return 1
  _rp_head=$(git rev-parse HEAD) || die "$STANDING_COMMAND: cannot resolve HEAD"
  _rp_base=""
  if [ -n "$1" ]; then
    _rp_base=$(git rev-parse --verify --quiet "$1^{commit}") || die "$STANDING_COMMAND: --base '$1' does not resolve"
  fi
  _rp_hm=$(head_moves) || die "$STANDING_COMMAND: cannot read HEAD reflog"
  _rp_tf=$(tree_fp_v2) || die "$STANDING_COMMAND: cannot snapshot working tree"
  _rp_out=$(perl -MJSON::PP -e "$STANDING_REPLAY_PL"'
    my ($raw, $digest, @guards) = @ARGV;
    # Without --base the recorded base stands, as in the manual replay.
    $guards[2] = (eval { JSON::PP->new->decode($raw)->{guards}[2] } // "") unless length $guards[2];
    my $entry = load_replays($raw, \@guards)->{$digest} or exit 0;
    my $note = $entry->{note}; utf8::encode($note);
    print "IDEMPOTENT_REPLAY=1\nSTANDING_DECISION=$entry->{decision}\nSTANDING_AUDIT_ID=$entry->{audit}\n",
          "STANDING_NOTE=$note\nNEXT_ACTION=diagnose\n";
  ' -- "$_rp_store" "$STANDING_DIGEST" "$(snum latest_finished_round)" "$_rp_head" "$_rp_base" "$SKIP_P3" "$_rp_hm" "$_rp_tf") \
    || die "$STANDING_COMMAND: cannot check earlier standing rulings"
  [ -n "$_rp_out" ] || return 1
  printf '%s\n' "$_rp_out"
}

# Each command names the round it has validated. Order: round, head, base, skip_p3, head_moves, tree_fp.
bind_standing_round() { STANDING_GUARDS=("$@"); }

# Called by commit_tx with everything staged. Publishes the receipt, then puts its actor and the replay entry
# into the staged files. On failure the staged files are useless and nothing has been committed.
authorize_standing_tx() {
  _au_dir="$1"
  _au_out=$(standing_authority --branch "$BRANCH" --review-nonce="$(sget review_nonce)" --round "${STANDING_GUARDS[0]}" \
    --head "${STANDING_GUARDS[1]}" --base "${STANDING_GUARDS[2]}") || {
    printf 't3-cr-state: %s: %s\n' "$STANDING_COMMAND" "$(standing_reason "$_au_out")" >&2
    return 1
  }
  # A manual or session call must never match a standing ruling, so the legacy replay slot of this command is
  # emptied. Its other keys stay: ack-rules reads risk_last_accepted_round.
  case "$STANDING_COMMAND" in
    accept-risk) _au_slot=risk_last_accepted_fp ;;
    downgrade-p1) _au_slot=p1_appeal_last_fp ;;
    *) _au_slot="" ;;
  esac
  STANDING_REPORT=$(printf '%s' "$_au_out" | perl -MJSON::PP -e "$STANDING_REPLAY_PL"'
    my ($dir, $token, $slot, $digest, $decision, $raw, @guards) = @ARGV;
    my $r = do { local $/; JSON::PP->new->utf8->decode(scalar <STDIN>) };
    my ($audit, $rule, $note) = @$r{qw(auditId ruleId note)};
    $audit =~ /\ASA-[0-9a-f]{32}\z/ && $rule =~ /\ASR-[0-9a-f]{16,64}\z/ && $note !~ /[\r\n]/
      && $r->{actionDigest} eq $digest or die "unexpected answer from the standing authority\n";
    my $actor = "standing rule $rule audit $audit";

    sub slurp { my ($p) = @_; open(my $fh, "<:raw", $p) or die "cannot read $p: $!\n"; local $/; my $d = <$fh>; close $fh; return $d // ""; }
    sub spew { my ($p, $d) = @_; open(my $fh, ">:raw", $p) or die "cannot write $p: $!\n"; print $fh $d and close $fh or die "cannot write $p: $!\n"; }
    for my $path ("$dir/ledger.full", "$dir/scope-whitelist.full") {
      next if $path =~ /whitelist/ && !-e $path;
      my $text = slurp($path);
      ($text =~ s/\Q$token\E/$actor/g) == 1 or die "the staged ruling does not name its actor exactly once\n";
      spew($path, $text);
    }

    my $entries = load_replays($raw, \@guards);
    $entries->{$digest} = { audit => $audit, decision => $decision, note => $note };
    my $store = JSON::PP->new->ascii->canonical->encode({ guards => [map { "$_" } @guards], entries => $entries });
    my $state = slurp("$dir/state.full");
    $state =~ s/^standing_replays=.*\n//mg;
    $state =~ s/^\Q$slot\E=.*$/$slot=/mg if length $slot;
    spew("$dir/state.full", $state . "standing_replays=$store\n");

    utf8::encode($note);
    print "STANDING_AUDIT_ID=$audit\nSTANDING_NOTE=$note\n";
  ' -- "$_au_dir" "$STANDING_ACTOR" "$_au_slot" "$STANDING_DIGEST" "$STANDING_DECISION" "$(sget standing_replays)" "${STANDING_GUARDS[@]}")
}
