# t3-standing-lib.sh - thin shell side of standing rules, sourced by t3-autonomous-state.sh (bash 3.2, set -u).
#
# All matching and authorization happens in t3-standing.py. Without a rules file nothing here starts Python or
# creates a file, and every failure leaves the existing manual behavior in place.
# Uses from the caller: BASE_DIR PROJECT_KEY ORIG_ARGS FILE_ARG JSON_ARG DEDUPE_KEY_ARG GROUP_ARG TARGET_REF_ARG
# WORKTREE_GROUP_HINT RESOLVED_STATE_FILE, die, self_path, run_auto_perl and read_json_input_to_file.

standing_rules_exist() {
  [ -e "$BASE_DIR/standing/rules.json" ] || [ -L "$BASE_DIR/standing/rules.json" ]
}

standing_python() {
  command -v python3 >/dev/null 2>&1 || return 127
  # The project key lets Python refuse if it resolved another project than this shell did.
  _sp_cmd="$1"; shift
  python3 -I -B "$(dirname "$(self_path)")/t3-standing.py" "$_sp_cmd" --shell --project-key="$PROJECT_KEY" "$@"
}

standing_refuse() {
  printf 'ALLOWED=0\nDECISION=manual-required\nREASON=%s\n' "$1"
  exit 1
}

# Print the match keys for an evaluate-risk input. They say that a rule exists, never that anything is allowed.
standing_match_keys() {
  _smk_cat=$(perl -MJSON::PP -MEncode -e '
    open(my $fh, "<:raw", $ARGV[0]) or exit 1;
    local $/; my $d = eval { JSON::PP->new->utf8->decode(scalar <$fh>) };
    exit 1 unless ref($d) eq "HASH" && defined($d->{category}) && !ref($d->{category});
    exit 1 if $d->{category} =~ /[\x00-\x1f]/;
    print Encode::encode("UTF-8", $d->{category});
  ' -- "$1") || return 0
  _smk_out=$(standing_python match --category="$_smk_cat" 2>/dev/null) || return 0
  case "$_smk_out" in STANDING_MATCH=1*) ;; *) return 0 ;; esac
  # The CR engine owns its rulings, inside a group too. A CR choice that runs no command uses record-standing-decision.
  case "$_smk_cat" in
    cr-4r-known-risk) _smk_next="t3-cr-state.sh accept-risk --standing-decision DOSSIER FP" ;;
    cr-4d-scope-adjudication) _smk_next="t3-cr-state.sh adjudicate-scope --standing-decision DOSSIER FP" ;;
    rule-file-edit-4h) _smk_next="t3-cr-state.sh ack-rules --standing-decision DOSSIER FP" ;;
    p1-dispute-or-downgrade) _smk_next="t3-cr-state.sh downgrade-p1 --standing-decision DOSSIER FP" ;;
    *)
      _smk_next="t3-autonomous-state.sh record-standing-decision --file DOSSIER --dedupe-key KEY"
      [ -z "$GROUP_ARG$WORKTREE_GROUP_HINT" ] || _smk_next="t3-flow.py group submit --decision DOSSIER" ;;
  esac
  printf '%s\nSTANDING_NEXT=%s\n' "$_smk_out" "$_smk_next"
}

standing_evaluate_risk() {
  _ser_out=$(run_auto_perl evaluate-risk "$RESOLVED_STATE_FILE" "" "$1"); _ser_rc=$?
  [ -z "$_ser_out" ] || printf '%s\n' "$_ser_out"
  case "$_ser_rc:$_ser_out" in 1:ACTIVE=0*) standing_match_keys "$1" ;; esac
  return "$_ser_rc"
}

standing_record_decision() {
  _srd_i=1
  while [ "$_srd_i" -lt "${#ORIG_ARGS[@]}" ]; do
    case "${ORIG_ARGS[$_srd_i]}" in
      --file|--json|--dedupe-key|--group|--target-ref) _srd_i=$((_srd_i + 2)) ;;
      *) die "record-standing-decision does not accept ${ORIG_ARGS[$_srd_i]}" ;;
    esac
  done
  [ -n "$FILE_ARG$JSON_ARG" ] || die "record-standing-decision requires --file or --json"
  [ -n "$DEDUPE_KEY_ARG" ] || die "record-standing-decision requires --dedupe-key KEY"
  [ -z "$TARGET_REF_ARG" ] || [ -n "$GROUP_ARG" ] || die "--target-ref requires --group"
  _tmp=$(mktemp "${TMPDIR:-/tmp}/t3-standing.XXXXXX") || die "cannot create temp file"
  trap 'rm -f "$_tmp"' EXIT
  read_json_input_to_file "$FILE_ARG" "$JSON_ARG" "$_tmp"
  standing_rules_exist || standing_refuse "no standing rule exists"
  set -- --path=ungrouped --file="$_tmp" --dedupe-key="$DEDUPE_KEY_ARG"
  [ -z "$GROUP_ARG" ] || set -- "$@" --group="$GROUP_ARG"
  [ -z "$TARGET_REF_ARG" ] || set -- "$@" --target-ref="$TARGET_REF_ARG"
  _srd_out=$(standing_python authorize "$@"); _srd_rc=$?
  # Trust only a complete answer; anything else, such as a crash, is a refusal.
  case "$_srd_rc:$_srd_out" in
    0:ACTIVE=0*ALLOWED=1*STANDING_AUDIT_ID=SA-*STANDING_NOTE=*) printf '%s\n' "$_srd_out"; exit 0 ;;
    1:ALLOWED=0*) printf '%s\n' "$_srd_out"; exit 1 ;;
    2:*) exit 2 ;;
  esac
  standing_refuse "the standing rule authority is unavailable"
}
