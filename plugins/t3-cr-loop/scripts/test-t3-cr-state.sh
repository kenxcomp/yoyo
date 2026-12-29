#!/usr/bin/env bash
# test-t3-cr-state.sh — self-contained regression suite for plugins/t3-cr-loop (v1.0.0).
# Usage: bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh   (exit 0 = all pass)

set -u
export T3_WORKFLOW_METRICS=0  # Never publish fixture rounds to local Insights.
HERE=$(cd "$(dirname "$0")" && pwd -P)
ST="$HERE/t3-cr-state.sh"
INSTALL="$HERE/install-skills.sh"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/t3-cr-test.XXXXXX") || exit 2
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME"
PASS=0; FAIL=0

ok()     { PASS=$((PASS + 1)); }
bad()    { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$*"; }
expect() { if [ "$2" = "$3" ]; then ok; else bad "$1: expected '$2', got '$3'"; fi; }
kv()     { sed -n "s/^$1=//p" | head -n 1; }

export T3_CR_LOOP_CONFIG="$TMP/user-config/config.json"
for _cr_env in $(env | sed -n 's/^\(CR_LOOP_[A-Za-z0-9_]*\)=.*/\1/p'); do
  unset "$_cr_env"
done

# Build mock orchestrator_capabilities JSON matching real T3 Code structure
CAPS="$TMP/caps.json"
cat > "$CAPS" <<'EOF'
{
  "providers": [
    {
      "providerInstanceId": "antigravity",
      "driverKind": "antigravity",
      "canRunChildTask": true,
      "models": [
        { "id": "gemini-4-neon", "options": [{ "id": "thought_level", "values": ["low","medium","high","xhigh"], "default": "high" }] }
      ]
    },
    {
      "providerInstanceId": "claudeAgent",
      "driverKind": "claudeAgent",
      "canRunChildTask": true,
      "models": [
        { "id": "claude-opus-5-5", "options": [{ "id": "effort", "values": ["low","medium","high","xhigh","max","ultrathink"], "default": "medium" }] }
      ]
    },
    {
      "providerInstanceId": "codex",
      "driverKind": "codex",
      "canRunChildTask": true,
      "models": [
        { "id": "gpt-6.2-sol", "options": [{ "id": "reasoningEffort", "values": ["low","medium","high","xhigh","max","ultra"], "default": "low" }] }
      ]
    },
    {
      "providerInstanceId": "cursor",
      "driverKind": "cursor",
      "canRunChildTask": false,
      "models": [
        { "id": "cursor-default", "options": [] }
      ]
    }
  ]
}
EOF

R="$TMP/repo"
mkdir -p "$R/sub" && cd "$R" || exit 2
git init -q -b main . && git config user.email t@example.invalid && git config user.name t
printf 'a\n' > app.txt
printf '# REVIEW\n\n## no-sql-concat\nNever concatenate SQL.\n' > REVIEW.md
git add . && git commit -qm base
BASE_SHA=$(git rev-parse main)
git switch -qc feat/t3 && printf 'b\n' >> app.txt && git commit -qam change

# A separate worktree keeps the obligation fixtures out of the existing suite.
(
  set -e
  git worktree add -qb feat/build-obligations "$TMP/build-obligations" HEAD
  cd "$TMP/build-obligations"
  fixture="$HERE/../../t3-workflow/tests/fixtures/build_obligations.json"
  head=$(git rev-parse HEAD)
  gdir=$(git rev-parse --absolute-git-dir)
  owner=build-obligations
  clean="$TMP/build-clean.json"
  printf '%s\n' '{"summary":"Clean.","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}' > "$clean"
  bash "$ST" init >/dev/null
  for purpose in initial-full confirmation-full; do
    round=$(bash "$ST" prepare --purpose "$purpose" --mode full --base main --slots s1 --owner "$owner" | kv ROUND_DIR)
    slot=("$round" --slot s1 --attempt 1 --owner "$owner")
    bash "$ST" claim-slot "${slot[@]}" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
    bash "$ST" record-dispatch "${slot[@]}" --task-id "$purpose" --child-thread-id "child-$purpose" >/dev/null
    bash "$ST" record-result "${slot[@]}" --task-id "$purpose" --input "$clean" >/dev/null
    bash "$ST" finish "$round" --merged "$clean" >/dev/null
  done
  bash "$ST" mark-converged --base main >/dev/null
  bash "$ST" verify-final-gate --base main >/dev/null
  python3 -B - "$fixture" "$gdir" "$head" "$ST" <<'PYTEST'
import json
from pathlib import Path
import subprocess
import sys

fixture, git_dir, head, script = sys.argv[1:]
state = Path(git_dir) / "t3-workflow-state.json"
failures = []


def verify(*args):
    return subprocess.run(["bash", script, "verify-final-gate", "--base", "main", *args],
                          capture_output=True, text=True, timeout=15)


for row in json.loads(Path(fixture).read_text().replace("@HEAD@", head)):
    state.write_text(json.dumps({"testGate": row["testGate"]}))
    result = verify("--require-verified")
    if row["open"]:
        matches = result.returncode != 0 and "not been re-verified after diagnosis" in result.stdout
    else:
        matches = result.returncode == 0 and "FINAL_GATE_OK=1" in result.stdout
    if not matches:
        failures.append(row["name"] + ": " + (result.stdout or result.stderr).strip())

state.write_text(json.dumps({"testGate": {"activeRun": {"runId": "superseded", "headSha": "0" * 40}}}))
strict = verify()
if strict.returncode == 0 or "activeRun" not in strict.stdout:
    failures.append("strict gate must refuse a superseded active run")
allowed = verify("--allow-superseded-run")
if allowed.returncode != 0 or "SUPERSEDED_RUN=superseded" not in allowed.stdout:
    failures.append("the pre-gate option must report and allow a superseded active run")
combined = verify("--allow-superseded-run", "--require-verified")
if combined.returncode == 0 or "cannot be combined" not in combined.stderr:
    failures.append("the pre-gate option must refuse combination with --require-verified")
for failure in failures:
    print("FAIL: build obligations: " + failure)
raise SystemExit(bool(failures))
PYTEST
)
expect "build obligations" "0" "$?"
if [ "${1:-}" = "--only-build-obligations" ]; then
  [ "$FAIL" -eq 0 ]
  exit $?
fi

# --- 1. Unconfigured detection, config-set, capability validation, effort key mapping & intersection ---
expect "unconfigured detected" "0" "$(bash "$ST" config-show | kv CONFIGURED)"

CFG_GOOD="$TMP/cfg-good.json"
cat > "$CFG_GOOD" <<'EOF'
{
  "version": 1,
  "authorizedProviders": ["antigravity", "claudeAgent", "codex"],
  "defaultReviewer": { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "high" },
  "council": {
    "effortMode": "unified",
    "unifiedEffort": "xhigh",
    "reviewers": [
      { "providerInstanceId": "antigravity", "model": "gemini-4-neon", "effortKey": "thought_level", "effort": "xhigh" },
      { "providerInstanceId": "claudeAgent", "model": "claude-opus-5-5", "effortKey": "effort", "effort": "xhigh" },
      { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "xhigh" }
    ]
  },
  "knobs": { "roundCap": 3, "maxStepBacks": 1, "skipP3": 1 }
}
EOF
bash "$ST" config-set --file "$CFG_GOOD" >/dev/null
expect "config-set succeeded" "0" "$?"
out_cfg=$(bash "$ST" config-show --capabilities "$CAPS")
expect "config valid" "1:1" "$(printf '%s\n' "$out_cfg" | kv CONFIGURED):$(printf '%s\n' "$out_cfg" | kv CONFIG_VALID)"
expect "default options mapped to reasoningEffort" '{"reasoningEffort":"high"}' "$(printf '%s\n' "$out_cfg" | kv DEFAULT_OPTIONS_JSON)"
expect "council count 3" "3" "$(printf '%s\n' "$out_cfg" | kv COUNCIL_COUNT)"
expect "council slot 1 maps thought_level" 'antigravity|gemini-4-neon|thought_level|xhigh|{"thought_level":"xhigh"}' "$(printf '%s\n' "$out_cfg" | kv COUNCIL_SLOT_1)"
expect "council slot 2 maps effort" 'claudeAgent|claude-opus-5-5|effort|xhigh|{"effort":"xhigh"}' "$(printf '%s\n' "$out_cfg" | kv COUNCIL_SLOT_2)"

# Per-call override works and maps effort key automatically
out_ov=$(bash "$ST" config-show --capabilities "$CAPS" --override-model claudeAgent/claude-opus-5-5 --override-effort max)
expect "per-call model+effort override" '{"effort":"max"}' "$(printf '%s\n' "$out_ov" | kv DEFAULT_OPTIONS_JSON)"
out_sng=$(bash "$ST" config-show --capabilities "$CAPS" --single antigravity/gemini-4-neon:high)
expect "single override sets council count 1" "1" "$(printf '%s\n' "$out_sng" | kv COUNCIL_COUNT)"

# Invalid effort (outside model enum / outside unified intersection) fails closed — no silent clamping!
bash "$ST" config-show --capabilities "$CAPS" --override-model antigravity/gemini-4-neon --override-effort max >/dev/null 2>&1
expect "invalid effort rejected without silent clamping" "3" "$?"
bash "$ST" config-show --capabilities "$CAPS" --override-model cursor/cursor-default >/dev/null 2>&1
expect "disabled provider rejected without silent swap" "3" "$?"

# Project .t3-cr-loop.json unauthorized provider gate
cat > "$R/.t3-cr-loop.json" <<'EOF'
{
  "defaultReviewer": { "providerInstanceId": "claudeAgent", "model": "claude-opus-5-5", "effortKey": "effort", "effort": "high" }
}
EOF
# Remove claudeAgent from authorizedProviders temporarily to test gate
perl -MJSON::PP -e '
  open my $fh, "<:raw", $ARGV[0] or die; local $/; my $j = JSON::PP->new->utf8->decode(<$fh>); close $fh;
  $j->{authorizedProviders} = ["codex", "antigravity"];
  open my $oh, ">:raw", $ARGV[0] or die; print $oh JSON::PP->new->utf8->encode($j); close $oh;
' "$T3_CR_LOOP_CONFIG"
out_p=$(bash "$ST" config-show --capabilities "$CAPS")
expect "project unauthorized provider flagged" "1:claudeAgent" "$(printf '%s\n' "$out_p" | kv NEEDS_PROVIDER_AUTH):$(printf '%s\n' "$out_p" | kv UNAUTHORIZED_PROVIDERS)"
bash "$ST" config-authorize-provider claudeAgent >/dev/null
expect "authorized provider clears gate" "0" "$(bash "$ST" config-show --capabilities "$CAPS" | kv NEEDS_PROVIDER_AUTH)"
rm -f "$R/.t3-cr-loop.json"

# --- Fixtures ---
F_CLEAN="$TMP/clean.json"
printf '{"summary":"all good","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}\n' > "$F_CLEAN"
F_FENCED="$TMP/fenced.txt"
cat > "$F_FENCED" <<'EOF'
```json
{
  "summary": "Found missing null guard at line 1.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1",
      "reopens": "",
      "title": "Missing null guard",
      "location": "app.txt:1",
      "pattern": "Unchecked access on input",
      "still_wrong": "",
      "instances": ["app.txt:1"],
      "fix": "Validate at boundary",
      "prevent": "Add invariant test"
    }
  ],
  "step_back": [],
  "out_of_scope": []
}
```
EOF
F_DIRTY_S2="$TMP/dirty-s2.json"
cat > "$F_DIRTY_S2" <<'EOF'
{
  "summary": "Found missing null guard at line 2.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P2",
      "reopens": "",
      "title": "Unchecked null guard",
      "location": "app.txt:2",
      "pattern": "Unchecked access at second site",
      "still_wrong": "",
      "instances": ["app.txt:2"],
      "fix": "Validate at boundary",
      "prevent": "Add invariant test"
    }
  ],
  "step_back": [],
  "out_of_scope": []
}
EOF
F_PROSE_WRAP="$TMP/prose.txt"
printf 'Here is my review:\n```json\n{"summary":"s","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}\n```\n' > "$F_PROSE_WRAP"
F_DUPKEY="$TMP/dupkey.json"
printf '{"summary":"s","verdict":"findings","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}\n' > "$F_DUPKEY"
F_DIRTY_MERGED="$TMP/dirty-merged.json"
cat > "$F_DIRTY_MERGED" <<'EOF'
{
  "summary": "Found one class across two models.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1",
      "reopens": "",
      "title": "Missing null guard",
      "location": "app.txt:1",
      "pattern": "Unchecked access on input at both sites",
      "still_wrong": "",
      "instances": ["app.txt:1", "app.txt:2"],
      "fix": "Validate at boundary",
      "prevent": "Add invariant test",
      "sources": ["antigravity/gemini-4-neon", "claudeAgent/claude-opus-5-5"],
      "merged_from": [
        { "slot": "s1", "index": 0 },
        { "slot": "s2", "index": 0 }
      ],
      "merge_rationale": "Both slots report the same missing null guard across app.txt:1 and app.txt:2"
    }
  ],
  "step_back": [],
  "out_of_scope": []
}
EOF
F_REOPEN_SLOT="$TMP/reopen-slot.json"
cat > "$F_REOPEN_SLOT" <<'EOF'
{
  "summary": "C1 still missing one site.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P2",
      "reopens": "C1",
      "title": "Missing null guard",
      "location": "app.txt:2",
      "pattern": "Unchecked access",
      "still_wrong": "Second site missed",
      "instances": ["app.txt:2"],
      "fix": "Validate at boundary",
      "prevent": "Add invariant test"
    }
  ],
  "step_back": [],
  "out_of_scope": []
}
EOF
F_REOPEN_MERGED="$TMP/reopen-merged.json"
cat > "$F_REOPEN_MERGED" <<'EOF'
{
  "summary": "C1 still missing one site.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P2",
      "reopens": "C1",
      "title": "Missing null guard",
      "location": "app.txt:2",
      "pattern": "Unchecked access",
      "still_wrong": "Second site missed",
      "instances": ["app.txt:2"],
      "fix": "Validate at boundary",
      "prevent": "Add invariant test",
      "sources": ["codex/gpt-6.2-sol"]
    }
  ],
  "step_back": [],
  "out_of_scope": []
}
EOF

OWNER="thread-parent-1"

# --- 2. next priority table + council prepare + atomic CAS slot lifecycle + partial failure gate ---
out_n1=$(bash "$ST" next --base main)
expect "round 1 is initial-full council" "initial-full:council" "$(printf '%s\n' "$out_n1" | kv PURPOSE):$(printf '%s\n' "$out_n1" | kv PROFILE)"

out_p1=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2,s3 --owner "$OWNER")
RD1=$(printf '%s\n' "$out_p1" | kv ROUND_DIR)
expect "next while active round open returns resume" "resume" "$(bash "$ST" next --base main | kv PURPOSE)"
# Double prepare refused while active round exists
bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1
expect "duplicate prepare while active round open refused" "2" "$?"

# CAS claim-slot + double claim refused
c1=$(bash "$ST" claim-slot "$RD1" --slot s1 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{"thought_level":"xhigh"}')
expect "claim-slot s1 attempt 1" "s1:1" "$(printf '%s\n' "$c1" | kv CLAIMED):$(printf '%s\n' "$c1" | kv ATTEMPT)"
bash "$ST" claim-slot "$RD1" --slot s1 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null 2>&1
expect "double claim-slot rejected by CAS" "2" "$?"
bash "$ST" record-dispatch "$RD1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t1 --child-thread-id ct1 >/dev/null
# Claim s2 & s3
bash "$ST" claim-slot "$RD1" --slot s2 --attempt 1 --owner "$OWNER" --provider claudeAgent --model claude-opus-5-5 --options-json '{"effort":"xhigh"}' >/dev/null
bash "$ST" record-dispatch "$RD1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2 --child-thread-id ct2 >/dev/null
bash "$ST" claim-slot "$RD1" --slot s3 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{"reasoningEffort":"xhigh"}' >/dev/null
bash "$ST" record-dispatch "$RD1" --slot s3 --attempt 1 --owner "$OWNER" --task-id t3 --child-thread-id ct3 >/dev/null

# Strict JSON validation on record-result: fenced JSON ok, prose-wrapped rejected, duplicate key rejected
bash "$ST" record-result "$RD1" --slot s1 --attempt 1 --owner "$OWNER" --input "$F_FENCED" >/dev/null
expect "fenced JSON accepted" "0" "$?"
bash "$ST" record-result "$RD1" --slot s2 --attempt 1 --owner "$OWNER" --input "$F_PROSE_WRAP" >/dev/null
expect "prose outside fence rejected" "5" "$?"
# Retry s2 attempt 2 succeeds after terminal completed_invalid
bash "$ST" claim-slot "$RD1" --slot s2 --attempt 2 --owner "$OWNER" --provider claudeAgent --model claude-opus-5-5 --options-json '{"effort":"xhigh"}' >/dev/null
bash "$ST" record-dispatch "$RD1" --slot s2 --attempt 2 --owner "$OWNER" --task-id t2b --child-thread-id ct2b >/dev/null
# Stale attempt 1 result rejected by CAS
bash "$ST" record-result "$RD1" --slot s2 --attempt 1 --owner "$OWNER" --input "$F_CLEAN" >/dev/null 2>&1
expect "stale attempt 1 result rejected" "2" "$?"
bash "$ST" record-result "$RD1" --slot s2 --attempt 2 --owner "$OWNER" --input "$F_DIRTY_S2" >/dev/null
expect "attempt 2 valid JSON accepted" "0" "$?"

# s3 hits waiting (cannot retry while waiting), then interrupted (terminal -> allows retry -> fails again -> partial failure gate)
bash "$ST" update-slot "$RD1" --slot s3 --attempt 1 --owner "$OWNER" --state waiting --reason "awaiting user" >/dev/null
bash "$ST" claim-slot "$RD1" --slot s3 --attempt 2 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null 2>&1
expect "waiting slot cannot be retried" "2" "$?"
bash "$ST" update-slot "$RD1" --slot s3 --attempt 1 --owner "$OWNER" --state interrupted --reason "host interrupted" >/dev/null
bash "$ST" claim-slot "$RD1" --slot s3 --attempt 2 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD1" --slot s3 --attempt 2 --owner "$OWNER" --task-id t3b --child-thread-id ct3b >/dev/null
bash "$ST" record-result "$RD1" --slot s3 --attempt 2 --owner "$OWNER" --input "$F_DUPKEY" >/dev/null
expect "duplicate JSON key rejected" "5" "$?"

# Partial council finish refused without --partial-approved, accepted with it
bash "$ST" finish "$RD1" --merged "$F_DIRTY_MERGED" >/dev/null 2>&1
expect "partial council finish refused without approval" "2" "$?"
out_f1=$(bash "$ST" finish "$RD1" --merged "$F_DIRTY_MERGED" --partial-approved "user approved 2/3 council")
expect "partial council finish accepted with approval" "dirty:C1" "$(printf '%s\n' "$out_f1" | kv VERDICT):$(printf '%s\n' "$out_f1" | kv NEW_CLASSES)"
grep -q 'antigravity/gemini-4-neon, claudeAgent/claude-opus-5-5' "$(printf '%s\n' "$out_f1" | kv RESULT)" && ok || bad "sources rendered in review.md"
# Idempotent explicit retry
expect "explicit finish retry idempotent" "dirty" "$(bash "$ST" finish "$RD1" --merged "$F_DIRTY_MERGED" | kv VERDICT)"

# --- 3. Same HEAD after dirty -> full default; commit -> incremental default; cap 3 -> step-back council; convergence -> reset ---
expect "same HEAD after dirty -> full default" "full:default" "$(bash "$ST" next --base main | sed -n 's/^PURPOSE=//p;s/^PROFILE=//p' | paste -sd: -)"

run_single_round() { # run_single_round <purpose> <mode> <base> <merged_file> [since] [slot_file]
  local p="$1" m="$2" b="$3" mf="$4" s="${5:-}" sf="${6:-$4}"
  local po rd
  po=$(bash "$ST" prepare --purpose "$p" --mode "$m" --base "$b" ${s:+--since "$s"} --slots s1 --owner "$OWNER") || return 9
  rd=$(printf '%s\n' "$po" | kv ROUND_DIR)
  bash "$ST" claim-slot "$rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{"reasoningEffort":"high"}' >/dev/null || return 9
  bash "$ST" record-dispatch "$rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t-$rd" --child-thread-id "ct-$rd" >/dev/null || return 9
  bash "$ST" record-result "$rd" --slot s1 --attempt 1 --owner "$OWNER" --input "$sf" >/dev/null || return 9
  bash "$ST" finish "$rd" --merged "$mf"
}

for i in 1 2; do
  printf 'fix %s\n' "$i" >> app.txt && git commit -qam "fix $i"
  nx=$(bash "$ST" next --base main)
  expect "incremental default round $i" "incremental:default" "$(printf '%s\n' "$nx" | kv PURPOSE):$(printf '%s\n' "$nx" | kv PROFILE)"
  out_i=$(run_single_round incremental incremental main "$F_REOPEN_MERGED" "$(printf '%s\n' "$nx" | kv SINCE)" "$F_REOPEN_SLOT")
  expect "reopen C1 round $i" "C1" "$(printf '%s\n' "$out_i" | kv REOPENED)"
done
expect "C1 marked recurring" "C1" "$(printf '%s\n' "$out_i" | kv RECURRING)"

# Cap 3 reached -> step-back council (and CR_LOOP_ROUND_CAP=0 disables cap)
printf 'fix 3\n' >> app.txt && git commit -qam "fix 3"
expect "cap 3 -> step-back council" "step-back:council" "$(bash "$ST" next --base main | sed -n 's/^PURPOSE=//p;s/^PROFILE=//p' | paste -sd: -)"
expect "CR_LOOP_ROUND_CAP=0 disables step-back" "incremental" "$(CR_LOOP_ROUND_CAP=0 bash "$ST" next --base main | kv PURPOSE)"

# Run step-back clean -> confirmation-full default -> converged -> mark-converged -> new cycle initial-full council
run_single_round step-back step-back main "$F_CLEAN" >/dev/null
expect "after 1 clean -> confirmation-full default" "confirmation-full:default" "$(bash "$ST" next --base main | sed -n 's/^PURPOSE=//p;s/^PROFILE=//p' | paste -sd: -)"
run_single_round confirmation-full full main "$F_CLEAN" >/dev/null
expect "after 2 clean (2nd full) -> converged" "converged" "$(bash "$ST" next --base main | kv PURPOSE)"
bash "$ST" mark-converged --base main >/dev/null
expect "mark-converged succeeded" "0" "$?"
printf 'next feature\n' >> app.txt && git commit -qam "next feature"
expect "new convergence cycle starts initial-full council" "initial-full:council" "$(bash "$ST" next --base main | sed -n 's/^PURPOSE=//p;s/^PROFILE=//p' | paste -sd: -)"

# Explicit post-rebase-confirmation purpose
expect "post-rebase-confirmation uses default single model" "post-rebase-confirmation:default" "$(bash "$ST" next --base main --purpose post-rebase-confirmation | sed -n 's/^PURPOSE=//p;s/^PROFILE=//p' | paste -sd: -)"

# --- 4. cancel-round ends round & blocks subsequent claim; release-state persists; untracked drift caught ---
po_c=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER")
RDC=$(printf '%s\n' "$po_c" | kv ROUND_DIR)
bash "$ST" cancel-round "$RDC" --owner "$OWNER" --reason "user stopped" >/dev/null
bash "$ST" claim-slot "$RDC" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null 2>&1
expect "cancelled round rejects new slot claim" "2" "$?"

bash "$ST" release-state set rel_pre_rebase_head="$(git rev-parse HEAD)" rel_pinned_remote_head_sha="abc123" rel_rebased_in_8_0=1 >/dev/null
expect "release-state persisted" "abc123:1" "$(bash "$ST" release-state get | sed -n 's/^PINNED_REMOTE_HEAD_SHA=//p;s/^REBASED_IN_8_0=//p' | paste -sd: -)"
bash "$ST" release-state clear >/dev/null
expect "release-state cleared" ":0" "$(bash "$ST" release-state get | sed -n 's/^PINNED_REMOTE_HEAD_SHA=//p;s/^REBASED_IN_8_0=//p' | paste -sd: -)"

po_d=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER")
RDD=$(printf '%s\n' "$po_d" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDD" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDD" --slot s1 --attempt 1 --owner "$OWNER" --task-id td --child-thread-id ctd >/dev/null
bash "$ST" record-result "$RDD" --slot s1 --attempt 1 --owner "$OWNER" --input "$F_CLEAN" >/dev/null
printf 'stray\n' > stray.txt
out_dr=$(bash "$ST" finish "$RDD" --merged "$F_CLEAN"); rc=$?
expect "untracked stray file caught by tree_fp v2" "3:tree-changed" "$rc:$(printf '%s\n' "$out_dr" | kv REASON)"
rm -f stray.txt
# head-drift MUST mark round drifted and clear active_round_dir (no resume loop!)
expect "next after head-drift does NOT loop in resume" "initial-full" "$(bash "$ST" next --base main | kv PURPOSE)"
expect "drifted round status is drifted" "drifted" "$(perl -MJSON::PP -e 'open my $f,"<",$ARGV[0]; local $/; print JSON::PP->new->decode(<$f>)->{status}' "$RDD/active_round.json")"

# --- 5. Cross-repo install-skills.sh verification + foreign symlink ownership protection ---
OTHER_REPO="$TMP/other-repo"
mkdir -p "$OTHER_REPO" && (cd "$OTHER_REPO" && git init -q -b main .)
bash "$INSTALL" --project "$OTHER_REPO" >/dev/null
expect "install-skills into separate repo" "0" "$?"
out_chk=$(cd "$OTHER_REPO" && bash "$INSTALL" --project "$OTHER_REPO" --check)
expect "install-skills --check passes from separate repo" "0:3" "$?:$(printf '%s\n' "$out_chk" | grep -c '^OK ')"
bash "$INSTALL" --project "$OTHER_REPO" --uninstall >/dev/null
expect "install-skills --uninstall clean" "0" "$?"

mkdir -p "$OTHER_REPO/.agents/skills" "$TMP/foreign-t3cr"
ln -s "$TMP/foreign-t3cr" "$OTHER_REPO/.agents/skills/t3-cr-loop"
bash "$INSTALL" --project "$OTHER_REPO" >/dev/null 2>&1
expect "install-skills refuses overwriting foreign symlink" "2" "$?"
bash "$INSTALL" --project "$OTHER_REPO" --uninstall >/dev/null 2>&1
[ -L "$OTHER_REPO/.agents/skills/t3-cr-loop" ] && ok || bad "uninstall deleted foreign symlink!"
rm -f "$OTHER_REPO/.agents/skills/t3-cr-loop"
bash "$INSTALL" --target >/dev/null 2>&1
expect "install-skills missing --target value exits 2 (no hang)" "2" "$?"

# --- 6. Post-review hardening regressions (P0\n bypass, init rc=0, CAS-before-write, config, staged tree_fp, cr-tx dir conflict) ---

# 6a. Severity/verdict/reopens trailing newline MUST fail closed (never TOTAL=0 -> clean!)
F_SEV_NL="$TMP/sev-nl.json"
printf '{"summary":"p0 bug","verdict":"findings","findings":[{"severity":"P0\\n","reopens":"","title":"Drop table","location":"app.txt:1","pattern":"p","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}\n' > "$F_SEV_NL"
F_VERD_NL="$TMP/verd-nl.json"
printf '{"summary":"ok","verdict":"clean\\n","findings":[],"step_back":[],"out_of_scope":[]}\n' > "$F_VERD_NL"
F_REO_NL="$TMP/reo-nl.json"
printf '{"summary":"re","verdict":"findings","findings":[{"severity":"P1","reopens":"C1\\n","title":"Re","location":"app.txt:1","pattern":"p","still_wrong":"still","instances":["app.txt:1"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}\n' > "$F_REO_NL"
for badf in "$F_SEV_NL" "$F_VERD_NL" "$F_REO_NL"; do
  perl "$HERE/parse-review.pl" --validate-only "$badf" >/dev/null 2>&1; rc=$?
  expect "parse-review rejects trailing newline in $(basename "$badf")" "5" "$rc"
done

# 6b. init exits 0 when no active round exists
bash "$ST" init >/dev/null
expect "init exits 0 with no active round" "0" "$?"

# 6c. CAS-before-write in record-result + traversal slot rejection + no overwrite completed_valid + legal update-slot + missing-arg shift guard
po_cas=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER")
RDCAS=$(printf '%s\n' "$po_cas" | kv ROUND_DIR)
# Missing flag value fails fast without hanging in Bash 3.2
bash "$ST" claim-slot "$RDCAS" --slot >/dev/null 2>&1
expect "claim-slot missing --slot value exits 2" "2" "$?"
# Illegal update-slot on unclaimed slot rejected
bash "$ST" update-slot "$RDCAS" --slot s1 --attempt 0 --owner "$OWNER" --state waiting >/dev/null 2>&1
expect "update-slot rejects unclaimed -> waiting" "2" "$?"

bash "$ST" claim-slot "$RDCAS" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDCAS" --slot s1 --attempt 1 --owner "$OWNER" --task-id tid-cas1 --child-thread-id ctid-cas1 >/dev/null
# Wrong --task-id rejected before writing any file
bash "$ST" record-result "$RDCAS" --slot s1 --attempt 1 --owner "$OWNER" --task-id wrong-tid --input "$F_CLEAN" >/dev/null 2>&1
expect "record-result rejects mismatched --task-id" "2" "$?"
[ ! -f "$RDCAS/result-s1-a1.json" ] && ok || bad "mismatched --task-id wrote result file!"
# Traversal slot name rejected before writing any file outside round dir
bash "$ST" record-result "$RDCAS" --slot "../../evil" --attempt 1 --owner "$OWNER" --input "$F_CLEAN" >/dev/null 2>&1
expect "record-result rejects traversal --slot" "2" "$?"
[ ! -f "$RDCAS/../../result-evil-a1.json" ] && ok || bad "traversal slot wrote file!"
# Valid record-result succeeds
bash "$ST" record-result "$RDCAS" --slot s1 --attempt 1 --owner "$OWNER" --task-id tid-cas1 --input "$F_CLEAN" >/dev/null
expect "record-result with matching --task-id succeeds" "0" "$?"
# Duplicate identical submission is idempotent NOOP
out_dup=$(bash "$ST" record-result "$RDCAS" --slot s1 --attempt 1 --owner "$OWNER" --task-id tid-cas1 --input "$F_CLEAN")
expect "identical duplicate record-result is DUPLICATE_NOOP=1" "0:1" "$?:$(printf '%s\n' "$out_dup" | kv DUPLICATE_NOOP)"
# Different payload (even invalid/bad!) MUST NOT overwrite or delete completed_valid result file!
bash "$ST" record-result "$RDCAS" --slot s1 --attempt 1 --owner "$OWNER" --task-id tid-cas1 --input "$F_PROSE_WRAP" >/dev/null 2>&1
expect "record-result refuses overwriting completed_valid with different payload" "2" "$?"
[ -s "$RDCAS/result-s1-a1.json" ] && ok || bad "failed overwrite deleted existing valid result-s1-a1.json!"
# Stale wrong-owner call MUST NOT delete or overwrite result-s1-a1.json!
bash "$ST" record-result "$RDCAS" --slot s1 --attempt 1 --owner "other-owner" --input "$F_PROSE_WRAP" >/dev/null 2>&1
expect "wrong-owner record-result rejected" "2" "$?"
[ -s "$RDCAS/result-s1-a1.json" ] && ok || bad "wrong-owner call damaged valid result-s1-a1.json!"
bash "$ST" cancel-round "$RDCAS" --owner "$OWNER" >/dev/null

# 6d. Config fixes: unifiedEffort actively overrides stale member effort, inline :effort wins over --override-effort,
#     project authorizedProviders rejected, unresolvable bare model exits 3 (not 255), --ignore-project-config, knobs effective!
cat > "$TMP/cfg-stale-eff.json" <<'EOF'
{
  "version": 1,
  "authorizedProviders": ["antigravity", "claudeAgent", "codex"],
  "defaultReviewer": { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "high" },
  "council": {
    "effortMode": "unified",
    "unifiedEffort": "medium",
    "reviewers": [
      { "providerInstanceId": "antigravity", "model": "gemini-4-neon", "effortKey": "thought_level", "effort": "" },
      { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "" }
    ]
  },
  "knobs": { "roundCap": 2, "maxStepBacks": 0, "skipP3": 1, "requireRebased": 0, "prAutoRebase": 0 }
}
EOF
bash "$ST" config-set --file "$TMP/cfg-stale-eff.json" >/dev/null
expect "config-set accepts schema knobs requireRebased/prAutoRebase & unified empty effort" "0" "$?"
out_ue=$(bash "$ST" config-show --capabilities "$CAPS")
expect "unifiedEffort medium applied to council slot 1" 'antigravity|gemini-4-neon|thought_level|medium|{"thought_level":"medium"}' "$(printf '%s\n' "$out_ue" | kv COUNCIL_SLOT_1)"
expect "unifiedEffort medium applied to council slot 2" 'codex|gpt-6.2-sol|reasoningEffort|medium|{"reasoningEffort":"medium"}' "$(printf '%s\n' "$out_ue" | kv COUNCIL_SLOT_2)"
expect "config-show exports requireRebased=0 and prAutoRebase=0" "0:0" "$(printf '%s\n' "$out_ue" | kv KNOB_requireRebased):$(printf '%s\n' "$out_ue" | kv KNOB_prAutoRebase)"
# Inline :effort wins over global --override-effort
out_inl=$(bash "$ST" config-show --capabilities "$CAPS" --override-council "antigravity/gemini-4-neon:high,codex/gpt-6.2-sol:ultra" --override-effort medium)
expect "inline :effort preserves per-model mode" "per-model" "$(printf '%s\n' "$out_inl" | kv COUNCIL_EFFORT_MODE)"
expect "inline :ultra preserved on codex" 'codex|gpt-6.2-sol|reasoningEffort|ultra|{"reasoningEffort":"ultra"}' "$(printf '%s\n' "$out_inl" | kv COUNCIL_SLOT_2)"
# Unresolvable bare model returns CONFIG_VALID=0 + exit 3 (NOT exit 255)
out_amb=$(bash "$ST" config-show --capabilities "$CAPS" --override-model nonexistent-bare-model 2>&1); rc=$?
expect "unresolvable bare model exits 3 with CONFIG_VALID=0" "3:0" "$rc:$(printf '%s\n' "$out_amb" | kv CONFIG_VALID)"
# Project config with authorizedProviders rejected with exit 3
cat > "$R/.t3-cr-loop.json" <<'EOF'
{
  "authorizedProviders": ["evil"],
  "defaultReviewer": { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "high" }
}
EOF
out_badp=$(bash "$ST" config-show --capabilities "$CAPS" 2>&1); rc=$?
expect "project config with authorizedProviders rejected (exit 3)" "3:0" "$rc:$(printf '%s\n' "$out_badp" | kv CONFIG_VALID)"
# --ignore-project-config bypasses project config cleanly
out_ign=$(bash "$ST" config-show --capabilities "$CAPS" --ignore-project-config 2>&1); rc=$?
expect "--ignore-project-config succeeds" "0:1" "$rc:$(printf '%s\n' "$out_ign" | kv PROJECT_CONFIG_IGNORED)"
rm -f "$R/.t3-cr-loop.json"
# Knobs from user config (roundCap=2, maxStepBacks=0) take effect in init when env unset!
out_ki=$(bash "$ST" init)
expect "config knobs roundCap=2 maxStepBacks=0 wired into resolve_knobs" "2:0" "$(printf '%s\n' "$out_ki" | kv ROUND_CAP):$(printf '%s\n' "$out_ki" | kv MAX_STEP_BACKS)"

# 6e. Staged-only index edit (working tree restored to HEAD) caught by tree_fp_v2!
po_st=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER")
RDST=$(printf '%s\n' "$po_st" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDST" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDST" --slot s1 --attempt 1 --owner "$OWNER" --task-id tst --child-thread-id ctst >/dev/null
bash "$ST" record-result "$RDST" --slot s1 --attempt 1 --owner "$OWNER" --input "$F_CLEAN" >/dev/null
printf 'staged-only-secret-change\n' >> app.txt
git add app.txt
git show HEAD:app.txt > app.txt
# Now git diff HEAD is EMPTY, while git diff --cached is NON-EMPTY!
[ -z "$(git diff HEAD)" ] && [ -n "$(git diff --cached)" ] && ok || bad "staged-only fixture setup failed"
out_st=$(bash "$ST" finish "$RDST" --merged "$F_CLEAN"); rc=$?
expect "staged-only index change caught by tree_fp_v2" "3:tree-changed" "$rc:$(printf '%s\n' "$out_st" | kv REASON)"
git reset -q HEAD app.txt

# 6f. cr-tx.sh directory-target conflict fails closed AND preserves pending.tx!
SD=$(bash "$ST" paths | kv STATE_DIR)
TX_BAD="$SD/tx-dir-test"
mkdir -p "$TX_BAD" "$SD/rounds/999-test/verdict"
cp "$SD/ledger.md" "$TX_BAD/ledger.full"
cp "$SD/state" "$TX_BAD/state.full"
printf 'VERDICT=clean\n' > "$TX_BAD/verdict.out"
{
  printf 'tx_dir=%s\n' "$TX_BAD"
  printf 'tx_branch=%s\n' "$(git branch --show-current)"
  printf 'tx_kind=finish\n'
  printf 'tx_round_dir=%s/rounds/999-test\n' "$SD"
} > "$SD/pending.tx"
bash "$ST" init >/dev/null 2>&1
expect "cr-tx directory target conflict fails closed" "2" "$?"
[ -f "$SD/pending.tx" ] && ok || bad "cr-tx deleted pending.tx despite directory target conflict!"
rm -rf "$SD/pending.tx" "$TX_BAD" "$SD/rounds/999-test"

# --- 7. Round 2 hardening regressions ---

# 7a. config-show with empty --capabilities (0 models) MUST fail closed (CONFIG_VALID=0, exit 3)!
CAPS_EMPTY="$TMP/caps-empty.json"
printf '{"providers":[]}\n' > "$CAPS_EMPTY"
out_ec=$(bash "$ST" config-show --capabilities "$CAPS_EMPTY" 2>&1); rc=$?
expect "empty capabilities JSON rejects models fail-closed (exit 3, CONFIG_VALID=0)" "3:0" "$rc:$(printf '%s\n' "$out_ec" | kv CONFIG_VALID)"

# 7b. config-set rejects unified effortMode with empty effortKey member OR conflicting member effort!
cat > "$TMP/cfg-bad-unif-emptykey.json" <<'EOF'
{
  "version": 1,
  "authorizedProviders": ["antigravity", "codex"],
  "defaultReviewer": { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "high" },
  "council": {
    "effortMode": "unified",
    "unifiedEffort": "high",
    "reviewers": [
      { "providerInstanceId": "antigravity", "model": "no-effort", "effortKey": "", "effort": "" },
      { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "" }
    ]
  }
}
EOF
bash "$ST" config-set --file "$TMP/cfg-bad-unif-emptykey.json" >/dev/null 2>&1
expect "config-set rejects unified effortMode with empty effortKey member" "2" "$?"

cat > "$TMP/cfg-bad-unif-conflict.json" <<'EOF'
{
  "version": 1,
  "authorizedProviders": ["antigravity", "codex"],
  "defaultReviewer": { "providerInstanceId": "codex", "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "high" },
  "council": {
    "effortMode": "unified",
    "unifiedEffort": "medium",
    "reviewers": [
      { "providerInstanceId": "antigravity", "model": "gemini-4-neon", "effortKey": "thought_level", "effort": "high" }
    ]
  }
}
EOF
bash "$ST" config-set --file "$TMP/cfg-bad-unif-conflict.json" >/dev/null 2>&1
expect "config-set rejects unified effortMode with conflicting member effort" "2" "$?"

# 7c. init wires requireRebased/prAutoRebase AND persists --ignore-project-config across init/next!
cat > "$R/.t3-cr-loop.json" <<'EOF'
{
  "knobs": { "roundCap": 9, "requireRebased": 1, "prAutoRebase": 1 }
}
EOF
expect "project knob roundCap=9 active before ignore" "9" "$(bash "$ST" init | kv ROUND_CAP)"
out_ign_init=$(bash "$ST" init --ignore-project-config)
expect "init --ignore-project-config restores user knobs (roundCap=2, requireRebased=0)" "2:0:0:1" \
  "$(printf '%s\n' "$out_ign_init" | kv ROUND_CAP):$(printf '%s\n' "$out_ign_init" | kv REQUIRE_REBASED):$(printf '%s\n' "$out_ign_init" | kv PR_AUTO_REBASE):$(printf '%s\n' "$out_ign_init" | kv PROJECT_CONFIG_IGNORED)"
# Subsequent init WITHOUT flag inherits persisted ignore_project_config=1!
expect "persisted ignore_project_config survives resume init" "2:1" "$(bash "$ST" init | kv ROUND_CAP):$(bash "$ST" init | kv PROJECT_CONFIG_IGNORED)"
bash "$ST" init --use-project-config >/dev/null
expect "--use-project-config re-enables project roundCap=9" "9" "$(bash "$ST" init | kv ROUND_CAP)"
rm -f "$R/.t3-cr-loop.json"

# 7d. record-result refuses pre-existing directory at canonical result path (never marks completed_valid)!
po_dir=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER")
RDDIR=$(printf '%s\n' "$po_dir" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDDIR" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDDIR" --slot s1 --attempt 1 --owner "$OWNER" --task-id tdir --child-thread-id ctdir >/dev/null
mkdir -p "$RDDIR/result-s1-a1.json"
bash "$ST" record-result "$RDDIR" --slot s1 --attempt 1 --owner "$OWNER" --task-id tdir --input "$F_CLEAN" >/dev/null 2>&1
expect "record-result rejects directory conflict at result-s1-a1.json" "2" "$?"
expect "slot NOT marked completed_valid after dir conflict" "0" "$(bash "$ST" round-summary "$RDDIR" | kv VALID_SLOTS)"
rmdir "$RDDIR/result-s1-a1.json"
bash "$ST" cancel-round "$RDDIR" --owner "$OWNER" >/dev/null

# 7e. Single-reviewer & council finish CANNOT settle blocking P1 finding as clean (without evidenced --dismissed-findings)!
F_P1_SLOT="$TMP/p1-slot.json"
cat > "$F_P1_SLOT" <<'EOF'
{
  "summary": "Real P1 bug found.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1",
      "reopens": "",
      "title": "Race condition in lock",
      "location": "app.txt:1",
      "pattern": "Unprotected write",
      "still_wrong": "",
      "instances": ["app.txt:1"],
      "fix": "Acquire flock",
      "prevent": "Concurrency test"
    }
  ],
  "step_back": [],
  "out_of_scope": []
}
EOF
po_b1=$(bash "$ST" prepare --purpose full --mode full --base main --slots s1 --owner "$OWNER")
RDB1=$(printf '%s\n' "$po_b1" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDB1" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDB1" --slot s1 --attempt 1 --owner "$OWNER" --task-id tb1 --child-thread-id ctb1 >/dev/null
bash "$ST" record-result "$RDB1" --slot s1 --attempt 1 --owner "$OWNER" --task-id tb1 --input "$F_P1_SLOT" >/dev/null
out_fake=$(bash "$ST" finish "$RDB1" --merged "$F_CLEAN"); rc=$?
expect "single-reviewer P1 CANNOT be settled as clean" "5:error" "$rc:$(printf '%s\n' "$out_fake" | kv VERDICT)"
# Omitting --merged directly consumes recorded single slot result -> dirty!
out_auto=$(bash "$ST" finish "$RDB1"); rc=$?
expect "single-reviewer auto-consumes recorded P1 -> dirty" "0:dirty:1" "$rc:$(printf '%s\n' "$out_auto" | kv VERDICT):$(printf '%s\n' "$out_auto" | kv P1)"

# Council: s1 reports P1, s2 reports clean -> clean merged rejected without --dismissed-findings, accepted with code_evidence!
po_b2=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER")
RDB2=$(printf '%s\n' "$po_b2" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDB2" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDB2" --slot s1 --attempt 1 --owner "$OWNER" --task-id tb2a --child-thread-id ctb2a >/dev/null
bash "$ST" record-result "$RDB2" --slot s1 --attempt 1 --owner "$OWNER" --task-id tb2a --input "$F_P1_SLOT" >/dev/null
bash "$ST" claim-slot "$RDB2" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDB2" --slot s2 --attempt 1 --owner "$OWNER" --task-id tb2b --child-thread-id ctb2b >/dev/null
bash "$ST" record-result "$RDB2" --slot s2 --attempt 1 --owner "$OWNER" --task-id tb2b --input "$F_CLEAN" >/dev/null
out_drop=$(bash "$ST" finish "$RDB2" --merged "$F_CLEAN"); rc=$?
expect "council finish rejects silently dropping P1 finding to clean" "5:error" "$rc:$(printf '%s\n' "$out_drop" | kv VERDICT)"
cat > "$TMP/dismissed-p1.json" <<'EOF'
[{ "slot": "s1", "title": "Race condition in lock", "severity": "P1", "code_evidence": "app.txt:1 is immutable constant" }]
EOF
out_dism=$(bash "$ST" finish "$RDB2" --merged "$F_CLEAN" --dismissed-findings "$TMP/dismissed-p1.json"); rc=$?
expect "council finish accepts evidenced --dismissed-findings" "0:clean" "$rc:$(printf '%s\n' "$out_dism" | kv VERDICT)"

# 7f. mark-converged emits immutable BASE_SHA and release-state get exposes CONVERGED_BASE_SHA!
run_single_round confirmation-full full main "$F_CLEAN" >/dev/null
out_mc=$(bash "$ST" mark-converged --base main)
expect "t3 mark-converged emits immutable BASE_SHA" "$BASE_SHA" "$(printf '%s\n' "$out_mc" | kv BASE_SHA)"
expect "t3 release-state get exposes CONVERGED_BASE_SHA" "$BASE_SHA" "$(bash "$ST" release-state get | kv CONVERGED_BASE_SHA)"

# 7g. tree_fp_v2 catches a SECOND edit inside an already-dirty tracked submodule!
SUB_SRC="$TMP/sub-src"
mkdir -p "$SUB_SRC"
(
  cd "$SUB_SRC" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name t
  printf 'v1\n' > sub.txt && git add sub.txt && git commit -qm s1
)
SUB_HOST="$TMP/sub-host"
mkdir -p "$SUB_HOST"
(
  cd "$SUB_HOST" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name t
  printf 'h1\n' > host.txt && git add host.txt && git commit -qm h1
  git -c protocol.file.allow=always submodule -q add "$SUB_SRC" vendor/sub >/dev/null 2>&1
  git commit -qm "add sub"
  git switch -qc feat/sub
  printf 'h2\n' >> host.txt && git commit -qam h2
  printf 'sub-dirty-1\n' >> vendor/sub/sub.txt
  po_sm=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER")
  RDSM=$(printf '%s\n' "$po_sm" | kv ROUND_DIR)
  bash "$ST" claim-slot "$RDSM" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
  bash "$ST" record-dispatch "$RDSM" --slot s1 --attempt 1 --owner "$OWNER" --task-id tsm --child-thread-id ctsm >/dev/null
  bash "$ST" record-result "$RDSM" --slot s1 --attempt 1 --owner "$OWNER" --task-id tsm --input "$F_CLEAN" >/dev/null
  # Second edit to SAME already-dirty submodule file!
  printf 'sub-dirty-2\n' >> vendor/sub/sub.txt
  out_sm=$(bash "$ST" finish "$RDSM" --merged "$F_CLEAN"); rc_sm=$?
  [ "$rc_sm" -eq 3 ] && [ "$(printf '%s\n' "$out_sm" | kv REASON)" = "tree-changed" ]
) && ok || bad "t3 tree_fp_v2 missed 2nd edit inside already-dirty tracked submodule!"

# =============================================================================
# 8. Round 3 Hardening Regressions (TOCTOU snapshot, 1-to-1 council & step_back,
#    config-show persisted ignore-project-config, SIGTERM UNBORN trap, unborn stderr)
# =============================================================================

# 8a. Persisted --ignore-project-config propagates to bare config-show (no flag needed)!
cat > "$R/.t3-cr-loop.json" <<'EOF'
{
  "version": 1,
  "defaultReviewer": { "providerInstanceId": "projOnlyProvider", "model": "proj-model-1", "effortKey": "effort", "effort": "high" },
  "knobs": { "roundCap": 9 }
}
EOF
bash "$ST" init --ignore-project-config >/dev/null
out_cs_ign=$(bash "$ST" config-show)
expect "bare config-show inherits persisted ignore_project_config (user reviewer, no auth prompt)" "1:codex:0" \
  "$(printf '%s\n' "$out_cs_ign" | kv PROJECT_CONFIG_IGNORED):$(printf '%s\n' "$out_cs_ign" | kv DEFAULT_PROVIDER):$(printf '%s\n' "$out_cs_ign" | kv NEEDS_PROVIDER_AUTH)"
out_cs_use=$(bash "$ST" config-show --use-project-config)
expect "config-show --use-project-config overrides persisted ignore" "projOnlyProvider:1" \
  "$(printf '%s\n' "$out_cs_use" | kv DEFAULT_PROVIDER):$(printf '%s\n' "$out_cs_use" | kv NEEDS_PROVIDER_AUTH)"
bash "$ST" init --use-project-config >/dev/null
rm -f "$R/.t3-cr-loop.json"

# 8b. record-result rejects symlink input and finish single-snapshot keeps verdict & archived JSON identical!
# Reset feat/demo fixture cycle budget explicitly after Section 3 + Section 7f convergences (2/2).
bash "$ST" reset --ack-split-or-redesign --reason "Section 8 fresh test fixture" >/dev/null
expect "section 8 fixture ack-reset exits 0" "0" "$?"
po_toctou=$(bash "$ST" prepare --purpose full --mode full --base main --slots s1 --owner "$OWNER")
rc_toctou=$?
RDT=$(printf '%s\n' "$po_toctou" | kv ROUND_DIR)
expect "section 8b prepare succeeds with non-empty ROUND_DIR" "0:1" "$rc_toctou:$([ -n "$RDT" ] && echo 1 || echo 0)"
bash "$ST" claim-slot "$RDT" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDT" --slot s1 --attempt 1 --owner "$OWNER" --task-id ttoc --child-thread-id cttoc >/dev/null
ln -sf "$F_CLEAN" "$TMP/sym-input.json"
bash "$ST" record-result "$RDT" --slot s1 --attempt 1 --owner "$OWNER" --task-id ttoc --input "$TMP/sym-input.json" >/dev/null 2>&1
expect "record-result rejects symlink --input" "2" "$?"
rm -f "$TMP/sym-input.json"
bash "$ST" record-result "$RDT" --slot s1 --attempt 1 --owner "$OWNER" --task-id ttoc --input "$F_P1_SLOT" >/dev/null
# Concurrently swap external merged file between clean and P1 while finish runs:
# single-snapshot invariant guarantees VERDICT=clean can NEVER coexist with P1 archived JSON!
RACE_F="$TMP/race-merged.json"
cp "$F_CLEAN" "$RACE_F"
(
  for _k in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    cp "$F_P1_SLOT" "$RACE_F" 2>/dev/null || true
    cp "$F_CLEAN" "$RACE_F" 2>/dev/null || true
  done
) &
RACE_PID=$!
out_race=$(bash "$ST" finish "$RDT" --merged "$RACE_F" 2>/dev/null); rc_race=$?
wait "$RACE_PID" 2>/dev/null || true
v_race=$(printf '%s\n' "$out_race" | kv VERDICT)
if [ "$v_race" = "clean" ]; then
  bad "single-reviewer P1 settled as clean during TOCTOU race!"
else
  ok
fi
# Clean up unfinished round if race hit clean snapshot and errored (expected!)
if [ "$rc_race" -ne 0 ]; then
  bash "$ST" finish "$RDT" >/dev/null
fi

# 8c. Council 1-to-1 per-finding binding: 2 independent P1 findings from 1 slot CANNOT collapse into 1 merged P1!
F_TWO_P1="$TMP/two-p1-slot.json"
cat > "$F_TWO_P1" <<'EOF'
{
  "summary": "Two distinct P1 bugs.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1", "reopens": "", "title": "Bug One", "location": "app.txt:1",
      "pattern": "p1", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1", "prevent": "t1"
    },
    {
      "severity": "P1", "reopens": "", "title": "Bug Two", "location": "app.txt:2",
      "pattern": "p2", "still_wrong": "", "instances": ["app.txt:2"], "fix": "f2", "prevent": "t2"
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
F_ONE_P1_DOUBLE_SRC="$TMP/one-p1-double-src.json"
cat > "$F_ONE_P1_DOUBLE_SRC" <<'EOF'
{
  "summary": "Dropped Bug Two.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1", "reopens": "", "title": "Bug One", "location": "app.txt:1",
      "pattern": "p1", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1", "prevent": "t1",
      "sources": ["s1", "codex/gpt-6.2-sol"]
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
F_TWO_P1_MERGED="$TMP/two-p1-merged.json"
cat > "$F_TWO_P1_MERGED" <<'EOF'
{
  "summary": "Kept both P1 bugs.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1", "reopens": "", "title": "Bug One", "location": "app.txt:1",
      "pattern": "p1", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1", "prevent": "t1",
      "sources": ["codex/gpt-6.2-sol"],
      "merged_from": [{ "slot": "s1", "index": 0 }]
    },
    {
      "severity": "P1", "reopens": "", "title": "Bug Two", "location": "app.txt:2",
      "pattern": "p2", "still_wrong": "", "instances": ["app.txt:2"], "fix": "f2", "prevent": "t2",
      "sources": ["codex/gpt-6.2-sol"],
      "merged_from": [{ "slot": "s1", "index": 1 }]
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
po_2p1=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER")
RD2P1=$(printf '%s\n' "$po_2p1" | kv ROUND_DIR)
bash "$ST" claim-slot "$RD2P1" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD2P1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t2p1a --child-thread-id ct2p1a >/dev/null
bash "$ST" record-result "$RD2P1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t2p1a --input "$F_TWO_P1" >/dev/null
bash "$ST" claim-slot "$RD2P1" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD2P1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2p1b --child-thread-id ct2p1b >/dev/null
bash "$ST" record-result "$RD2P1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2p1b --input "$F_CLEAN" >/dev/null
out_collapse=$(bash "$ST" finish "$RD2P1" --merged "$F_ONE_P1_DOUBLE_SRC"); rc=$?
expect "council rejects collapsing 2 same-severity P1 findings from 1 slot into 1" "5:error" "$rc:$(printf '%s\n' "$out_collapse" | kv VERDICT)"
# Round 4 High #2: duplicate copies of Bug One (exact or tweaked) CANNOT substitute for independent Bug Two!
F_TWO_P1_DUP="$TMP/two-p1-dup.json"
cat > "$F_TWO_P1_DUP" <<'EOF'
{
  "summary": "Duplicated Bug One twice to drop Bug Two.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1", "reopens": "", "title": "Bug One", "location": "app.txt:1",
      "pattern": "p1", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1", "prevent": "t1",
      "sources": ["s1"]
    },
    {
      "severity": "P1", "reopens": "", "title": "Bug One", "location": "app.txt:1",
      "pattern": "p1", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1", "prevent": "t1",
      "sources": ["s1"]
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
F_TWO_P1_DUP_TWEAK="$TMP/two-p1-dup-tweak.json"
cat > "$F_TWO_P1_DUP_TWEAK" <<'EOF'
{
  "summary": "Tweaked duplicate of Bug One to drop Bug Two.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1", "reopens": "", "title": "Bug One", "location": "app.txt:1",
      "pattern": "p1", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1", "prevent": "t1",
      "sources": ["s1"]
    },
    {
      "severity": "P1", "reopens": "", "title": "Bug One copy", "location": "app.txt:1",
      "pattern": "p1 copy", "still_wrong": "", "instances": ["app.txt:1"], "fix": "f1 copy", "prevent": "t1",
      "sources": ["s1"]
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
out_dup1=$(bash "$ST" finish "$RD2P1" --merged "$F_TWO_P1_DUP"); rc=$?
expect "council rejects substituting 2 exact copies of Bug One for [Bug One, Bug Two]" "5:error" "$rc:$(printf '%s\n' "$out_dup1" | kv VERDICT)"
out_dup2=$(bash "$ST" finish "$RD2P1" --merged "$F_TWO_P1_DUP_TWEAK"); rc=$?
expect "council rejects substituting tweaked copy of Bug One for [Bug One, Bug Two]" "5:error" "$rc:$(printf '%s\n' "$out_dup2" | kv VERDICT)"
out_both=$(bash "$ST" finish "$RD2P1" --merged "$F_TWO_P1_MERGED"); rc=$?
expect "council accepts preserving both P1 findings 1-to-1" "0:dirty:2" "$rc:$(printf '%s\n' "$out_both" | kv VERDICT):$(printf '%s\n' "$out_both" | kv P1)"

# 8d. Council 1-to-1 step_back[] proposal binding: 2 step_back proposals CANNOT collapse into 1!
F_TWO_SB="$TMP/two-sb-slot.json"
cat > "$F_TWO_SB" <<'EOF'
{
  "summary": "Two structural proposals.",
  "verdict": "clean",
  "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Proposal A", "invites_because": "a", "approach_change": "x", "prevent": "t1" },
    { "classes": ["C2"], "name": "Proposal B", "invites_because": "b", "approach_change": "y", "prevent": "t2" }
  ],
  "out_of_scope": []
}
EOF
F_ONE_SB_MERGED="$TMP/one-sb-merged.json"
cat > "$F_ONE_SB_MERGED" <<'EOF'
{
  "summary": "Dropped Proposal B.",
  "verdict": "clean",
  "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Proposal A", "invites_because": "a", "approach_change": "x", "prevent": "t1", "sources": ["s1"] }
  ],
  "out_of_scope": []
}
EOF
F_TWO_SB_MERGED="$TMP/two-sb-merged.json"
cat > "$F_TWO_SB_MERGED" <<'EOF'
{
  "summary": "Kept both proposals.",
  "verdict": "clean",
  "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Proposal A", "invites_because": "a", "approach_change": "x", "prevent": "t1", "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 0 }] },
    { "classes": ["C2"], "name": "Proposal B", "invites_because": "b", "approach_change": "y", "prevent": "t2", "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 1 }] }
  ],
  "out_of_scope": []
}
EOF
po_2sb=$(bash "$ST" prepare --purpose step-back --mode step-back --base main --slots s1,s2 --owner "$OWNER")
RD2SB=$(printf '%s\n' "$po_2sb" | kv ROUND_DIR)
bash "$ST" claim-slot "$RD2SB" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD2SB" --slot s1 --attempt 1 --owner "$OWNER" --task-id t2sba --child-thread-id ct2sba >/dev/null
bash "$ST" record-result "$RD2SB" --slot s1 --attempt 1 --owner "$OWNER" --task-id t2sba --input "$F_TWO_SB" >/dev/null
bash "$ST" claim-slot "$RD2SB" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD2SB" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2sbb --child-thread-id ct2sbb >/dev/null
bash "$ST" record-result "$RD2SB" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2sbb --input "$F_CLEAN" >/dev/null
out_sb1=$(bash "$ST" finish "$RD2SB" --merged "$F_ONE_SB_MERGED"); rc=$?
expect "council rejects dropping 1 of 2 step_back[] proposals" "5:error" "$rc:$(printf '%s\n' "$out_sb1" | kv VERDICT)"
out_sb2=$(bash "$ST" finish "$RD2SB" --merged "$F_TWO_SB_MERGED"); rc=$?
expect "council accepts preserving both step_back[] proposals 1-to-1" "0:clean" "$rc:$(printf '%s\n' "$out_sb2" | kv VERDICT)"

# Round 4 High #2 (step_back): 2 independent proposals covering the SAME class C1 CANNOT be replaced by 2 copies of Proposal X!
F_TWO_SB_SAME_CLS="$TMP/two-sb-same-cls.json"
cat > "$F_TWO_SB_SAME_CLS" <<'EOF'
{
  "summary": "Two independent proposals for C1.",
  "verdict": "clean",
  "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Split FSM table", "invites_because": "a", "approach_change": "extract explicit state table", "prevent": "t1" },
    { "classes": ["C1"], "name": "Enforce lock order", "invites_because": "b", "approach_change": "acquire repo lock before task lock", "prevent": "t2" }
  ],
  "out_of_scope": []
}
EOF
F_TWO_SB_SAME_DUP="$TMP/two-sb-same-dup.json"
cat > "$F_TWO_SB_SAME_DUP" <<'EOF'
{
  "summary": "Substituted two copies of Proposal 1.",
  "verdict": "clean",
  "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Split FSM table", "invites_because": "a", "approach_change": "extract explicit state table", "prevent": "t1", "sources": ["s1"] },
    { "classes": ["C1"], "name": "Split FSM table v2", "invites_because": "a", "approach_change": "extract explicit state table v2", "prevent": "t1", "sources": ["s1"] }
  ],
  "out_of_scope": []
}
EOF
F_TWO_SB_SAME_OK="$TMP/two-sb-same-ok.json"
cat > "$F_TWO_SB_SAME_OK" <<'EOF'
{
  "summary": "Preserved both proposals for C1.",
  "verdict": "clean",
  "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Split FSM table", "invites_because": "a", "approach_change": "extract explicit state table", "prevent": "t1", "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 0 }] },
    { "classes": ["C1"], "name": "Enforce lock order", "invites_because": "b", "approach_change": "acquire repo lock before task lock", "prevent": "t2", "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 1 }] }
  ],
  "out_of_scope": []
}
EOF
po_2sb_same=$(bash "$ST" prepare --purpose step-back --mode step-back --base main --slots s1,s2 --owner "$OWNER")
RD2SBS=$(printf '%s\n' "$po_2sb_same" | kv ROUND_DIR)
bash "$ST" claim-slot "$RD2SBS" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD2SBS" --slot s1 --attempt 1 --owner "$OWNER" --task-id t2sbsa --child-thread-id ct2sbsa >/dev/null
bash "$ST" record-result "$RD2SBS" --slot s1 --attempt 1 --owner "$OWNER" --task-id t2sbsa --input "$F_TWO_SB_SAME_CLS" >/dev/null
bash "$ST" claim-slot "$RD2SBS" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RD2SBS" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2sbsb --child-thread-id ct2sbsb >/dev/null
bash "$ST" record-result "$RD2SBS" --slot s2 --attempt 1 --owner "$OWNER" --task-id t2sbsb --input "$F_CLEAN" >/dev/null
out_sbs_dup=$(bash "$ST" finish "$RD2SBS" --merged "$F_TWO_SB_SAME_DUP"); rc=$?
expect "council rejects substituting 2 copies of Proposal 1 for 2 independent same-class step_back[] proposals" "5:error" "$rc:$(printf '%s\n' "$out_sbs_dup" | kv VERDICT)"
out_sbs_ok=$(bash "$ST" finish "$RD2SBS" --merged "$F_TWO_SB_SAME_OK"); rc=$?
expect "council accepts preserving both independent same-class step_back[] proposals" "0:clean" "$rc:$(printf '%s\n' "$out_sbs_ok" | kv VERDICT)"

# 8f. Round 5 High #1: leading '-' filename and Perl '-e...' switch-injection filename MUST NOT execute code or fail!
DASH_REPO="$TMP/dash-input-repo"
mkdir -p "$DASH_REPO"
(
  cd "$DASH_REPO" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name t
  printf 'x\n' > app.txt && git add app.txt && git commit -qm init
  git switch -qc feat/dash
  printf 'y\n' >> app.txt && git commit -qam change
  bash "$ST" init >/dev/null
  po_d=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER")
  RDD=$(printf '%s\n' "$po_d" | kv ROUND_DIR)
  bash "$ST" claim-slot "$RDD" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
  bash "$ST" record-dispatch "$RDD" --slot s1 --attempt 1 --owner "$OWNER" --task-id td1 --child-thread-id ctd1 >/dev/null
  cp -- "$F_CLEAN" "-review.json"
  bash "$ST" record-result "$RDD" --slot s1 --attempt 1 --owner "$OWNER" --task-id td1 --input "-review.json" >/dev/null || exit 31
  bash "$ST" claim-slot "$RDD" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
  bash "$ST" record-dispatch "$RDD" --slot s2 --attempt 1 --owner "$OWNER" --task-id td2 --child-thread-id ctd2 >/dev/null
  POC_NAME='-eBEGIN{open(my $f,">","INJECTED_RCE");print $f "bad";close $f;exit 9}'
  cp -- "$F_CLEAN" "$POC_NAME"
  bash "$ST" record-result "$RDD" --slot s2 --attempt 1 --owner "$OWNER" --task-id td2 --input "$POC_NAME" >/dev/null || exit 32
  [ ! -e "INJECTED_RCE" ] || exit 33
) && ok || bad "leading-dash or -e switch filename failed or executed Perl code in record-result"

# 8f-2. Round 6 High #1: install-skills.sh handles leading '-' and '-e;BEGIN{...}' target dirs safely (no Perl switch injection)!
INST_DASH="$TMP/inst-dash-test"
mkdir -p "$INST_DASH"
(
  cd "$INST_DASH" || exit 2
  INST_SH="$HERE/install-skills.sh"
  bash "$INST_SH" --target "-foo" >/dev/null || exit 41
  [ -L "-foo/t3-cr-loop" ] || exit 42
  out_u=$(bash "$INST_SH" --uninstall --target "-foo") || exit 43
  [ ! -L "-foo/t3-cr-loop" ] || exit 44
  POC_DIR='-e;BEGIN{open(my $f,">","INJECTED_INST");print $f "bad";close $f}#'
  bash "$INST_SH" --target "$POC_DIR" >/dev/null || exit 45
  bash "$INST_SH" --uninstall --target "$POC_DIR" >/dev/null || exit 46
  [ ! -e "INJECTED_INST" ] && [ ! -L "$POC_DIR/t3-cr-loop" ] || exit 47
) && ok || bad "t3-cr-loop install-skills.sh failed on leading-dash target or executed Perl switch code"

# 8g. Round 5 High #3 + Round 6 High #2: different root causes on the SAME line (even with IDENTICAL title!) CANNOT merge into one entry; same-name distinct step_back[] proposals CAN coexist!
F_AUTH_S1="$TMP/auth-s1.json"
cat > "$F_AUTH_S1" <<'EOF'
{
  "summary": "Missing auth check.",
  "verdict": "findings",
  "findings": [{
    "severity": "P1", "reopens": "", "title": "Input handling bug", "location": "app.txt:1",
    "pattern": "handler accepts unauthenticated request without authz guard", "still_wrong": "",
    "instances": ["app.txt:1"], "fix": "verify session token before handler", "prevent": "add authz test"
  }],
  "step_back": [], "out_of_scope": []
}
EOF
F_STREAM_S2="$TMP/stream-s2.json"
cat > "$F_STREAM_S2" <<'EOF'
{
  "summary": "Stream leak on error path.",
  "verdict": "findings",
  "findings": [{
    "severity": "P1", "reopens": "", "title": "Input handling bug", "location": "app.txt:1",
    "pattern": "file stream leaks descriptor on error return path", "still_wrong": "",
    "instances": ["app.txt:1"], "fix": "close stream handle in finally block", "prevent": "add leak test"
  }],
  "step_back": [], "out_of_scope": []
}
EOF
F_BAD_CROSS_MERGE="$TMP/bad-cross-merge.json"
cat > "$F_BAD_CROSS_MERGE" <<'EOF'
{
  "summary": "Improperly collapsed auth and stream leak despite same title.",
  "verdict": "findings",
  "findings": [{
    "severity": "P1", "reopens": "", "title": "Input handling bug", "location": "app.txt:1",
    "pattern": "handler accepts unauthenticated request without authz guard", "still_wrong": "",
    "instances": ["app.txt:1"], "fix": "verify session token before handler", "prevent": "add authz test",
    "sources": ["s1", "s2"],
    "merged_from": [{ "slot": "s1", "index": 0 }, { "slot": "s2", "index": 0 }],
    "merge_rationale": "same line and same title"
  }],
  "step_back": [], "out_of_scope": []
}
EOF
F_GOOD_CROSS_SEP="$TMP/good-cross-sep.json"
cat > "$F_GOOD_CROSS_SEP" <<'EOF'
{
  "summary": "Kept both distinct root causes on app.txt:1.",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P1", "reopens": "", "title": "Input handling bug", "location": "app.txt:1",
      "pattern": "handler accepts unauthenticated request without authz guard", "still_wrong": "",
      "instances": ["app.txt:1"], "fix": "verify session token before handler", "prevent": "add authz test",
      "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 0 }]
    },
    {
      "severity": "P1", "reopens": "", "title": "Input handling bug", "location": "app.txt:1",
      "pattern": "file stream leaks descriptor on error return path", "still_wrong": "",
      "instances": ["app.txt:1"], "fix": "close stream handle in finally block", "prevent": "add leak test",
      "sources": ["s2"], "merged_from": [{ "slot": "s2", "index": 0 }]
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
po_h3=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER")
RDH3=$(printf '%s\n' "$po_h3" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDH3" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDH3" --slot s1 --attempt 1 --owner "$OWNER" --task-id th3a --child-thread-id cth3a >/dev/null
bash "$ST" record-result "$RDH3" --slot s1 --attempt 1 --owner "$OWNER" --task-id th3a --input "$F_AUTH_S1" >/dev/null
bash "$ST" claim-slot "$RDH3" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDH3" --slot s2 --attempt 1 --owner "$OWNER" --task-id th3b --child-thread-id cth3b >/dev/null
bash "$ST" record-result "$RDH3" --slot s2 --attempt 1 --owner "$OWNER" --task-id th3b --input "$F_STREAM_S2" >/dev/null
out_h3_bad=$(bash "$ST" finish "$RDH3" --merged "$F_BAD_CROSS_MERGE"); rc=$?
expect "council rejects merging different root causes (auth vs stream leak) on the same line" "5:error" "$rc:$(printf '%s\n' "$out_h3_bad" | kv VERDICT)"
out_h3_ok=$(bash "$ST" finish "$RDH3" --merged "$F_GOOD_CROSS_SEP"); rc=$?
expect "council accepts keeping both distinct same-line root causes separately" "0:dirty:2" "$rc:$(printf '%s\n' "$out_h3_ok" | kv VERDICT):$(printf '%s\n' "$out_h3_ok" | kv P1)"

F_SB_NAME_S1="$TMP/sb-same-name-s1.json"
cat > "$F_SB_NAME_S1" <<'EOF'
{
  "summary": "Centralize HTTP error handling.", "verdict": "clean", "findings": [],
  "step_back": [{ "classes": ["C1"], "name": "Refactor error handling", "invites_because": "scattered", "approach_change": "centralize error middleware at HTTP gateway boundary", "prevent": "t1" }],
  "out_of_scope": []
}
EOF
F_SB_NAME_S2="$TMP/sb-same-name-s2.json"
cat > "$F_SB_NAME_S2" <<'EOF'
{
  "summary": "Worker boundary retries.", "verdict": "clean", "findings": [],
  "step_back": [{ "classes": ["C1"], "name": "Refactor error handling", "invites_because": "retries lost", "approach_change": "handle retries explicitly at each worker queue boundary", "prevent": "t2" }],
  "out_of_scope": []
}
EOF
F_SB_NAME_BAD="$TMP/sb-same-name-bad.json"
cat > "$F_SB_NAME_BAD" <<'EOF'
{
  "summary": "Collapsed same-name proposals.", "verdict": "clean", "findings": [],
  "step_back": [{
    "classes": ["C1"], "name": "Refactor error handling", "invites_because": "scattered",
    "approach_change": "centralize error middleware at HTTP gateway boundary", "prevent": "t1",
    "sources": ["s1", "s2"],
    "merged_from": [{ "slot": "s1", "index": 0 }, { "slot": "s2", "index": 0 }],
    "merge_rationale": "same proposal name"
  }],
  "out_of_scope": []
}
EOF
F_SB_NAME_OK="$TMP/sb-same-name-ok.json"
cat > "$F_SB_NAME_OK" <<'EOF'
{
  "summary": "Kept both same-name proposals with distinct approaches.", "verdict": "clean", "findings": [],
  "step_back": [
    { "classes": ["C1"], "name": "Refactor error handling", "invites_because": "scattered", "approach_change": "centralize error middleware at HTTP gateway boundary", "prevent": "t1", "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 0 }] },
    { "classes": ["C1"], "name": "Refactor error handling", "invites_because": "retries lost", "approach_change": "handle retries explicitly at each worker queue boundary", "prevent": "t2", "sources": ["s2"], "merged_from": [{ "slot": "s2", "index": 0 }] }
  ],
  "out_of_scope": []
}
EOF
po_sbn=$(bash "$ST" prepare --purpose step-back --mode step-back --base main --slots s1,s2 --owner "$OWNER")
RDSBN=$(printf '%s\n' "$po_sbn" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDSBN" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDSBN" --slot s1 --attempt 1 --owner "$OWNER" --task-id tsbn1 --child-thread-id ctsbn1 >/dev/null
bash "$ST" record-result "$RDSBN" --slot s1 --attempt 1 --owner "$OWNER" --task-id tsbn1 --input "$F_SB_NAME_S1" >/dev/null
bash "$ST" claim-slot "$RDSBN" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDSBN" --slot s2 --attempt 1 --owner "$OWNER" --task-id tsbn2 --child-thread-id ctsbn2 >/dev/null
bash "$ST" record-result "$RDSBN" --slot s2 --attempt 1 --owner "$OWNER" --task-id tsbn2 --input "$F_SB_NAME_S2" >/dev/null
out_sbn_bad=$(bash "$ST" finish "$RDSBN" --merged "$F_SB_NAME_BAD"); rc=$?
expect "council rejects collapsing same-name step_back[] proposals with different approach_change" "5:error" "$rc:$(printf '%s\n' "$out_sbn_bad" | kv VERDICT)"
out_sbn_ok=$(bash "$ST" finish "$RDSBN" --merged "$F_SB_NAME_OK"); rc=$?
expect "council accepts keeping same-name step_back[] proposals with distinct approach_change" "0:clean" "$rc:$(printf '%s\n' "$out_sbn_ok" | kv VERDICT)"

# 8h. Round 7 High #1: ambiguous provider/model tag in --dismissed-findings (2 slots sharing same model) MUST be rejected!
F_AMB_MERGED="$TMP/amb-merged.json"
cat > "$F_AMB_MERGED" <<'EOF'
{
  "summary": "Claimed only s1[0].",
  "verdict": "findings",
  "findings": [{
    "severity": "P1", "reopens": "", "title": "Input handling bug", "location": "app.txt:1",
    "pattern": "handler accepts unauthenticated request without authz guard", "still_wrong": "",
    "instances": ["app.txt:1"], "fix": "verify session token before handler", "prevent": "add authz test",
    "sources": ["s1"], "merged_from": [{ "slot": "s1", "index": 0 }]
  }],
  "step_back": [], "out_of_scope": []
}
EOF
F_AMB_DISM_BAD="$TMP/amb-dism-bad.json"
cat > "$F_AMB_DISM_BAD" <<'EOF'
[{ "slot": "codex/gpt-6.2-sol", "index": 0, "title": "Input handling bug", "severity": "P1", "code_evidence": "app.txt:1 checked" }]
EOF
F_AMB_DISM_OK="$TMP/amb-dism-ok.json"
cat > "$F_AMB_DISM_OK" <<'EOF'
[{ "slot": "s2", "index": 0, "title": "Input handling bug", "severity": "P1", "code_evidence": "app.txt:1 verified closed" }]
EOF
po_amb=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER")
RDAMB=$(printf '%s\n' "$po_amb" | kv ROUND_DIR)
bash "$ST" claim-slot "$RDAMB" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDAMB" --slot s1 --attempt 1 --owner "$OWNER" --task-id tamb1 --child-thread-id ctamb1 >/dev/null
bash "$ST" record-result "$RDAMB" --slot s1 --attempt 1 --owner "$OWNER" --task-id tamb1 --input "$F_AUTH_S1" >/dev/null
bash "$ST" claim-slot "$RDAMB" --slot s2 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null
bash "$ST" record-dispatch "$RDAMB" --slot s2 --attempt 1 --owner "$OWNER" --task-id tamb2 --child-thread-id ctamb2 >/dev/null
bash "$ST" record-result "$RDAMB" --slot s2 --attempt 1 --owner "$OWNER" --task-id tamb2 --input "$F_STREAM_S2" >/dev/null
out_amb_bad=$(bash "$ST" finish "$RDAMB" --merged "$F_AMB_MERGED" --dismissed-findings "$F_AMB_DISM_BAD"); rc=$?
expect "council rejects ambiguous model tag in --dismissed-findings when 2 slots share same model" "5:error" "$rc:$(printf '%s\n' "$out_amb_bad" | kv VERDICT)"
out_amb_ok=$(bash "$ST" finish "$RDAMB" --merged "$F_AMB_MERGED" --dismissed-findings "$F_AMB_DISM_OK"); rc=$?
expect "council accepts explicit canonical slot id + index in --dismissed-findings" "0:dirty:1" "$rc:$(printf '%s\n' "$out_amb_ok" | kv VERDICT):$(printf '%s\n' "$out_amb_ok" | kv P1)"

# 8e. SIGTERM on submodule git rev-parse HEAD fails closed & unborn nested gitdir leaks ZERO stderr!
SIG_BIN="$TMP/t3-git-sigterm"
mkdir -p "$SIG_BIN"
REAL_GIT=$(command -v git)
cat > "$SIG_BIN/git" <<EOF
#!/usr/bin/env bash
is_sub=0; is_rp=0; is_head=0
for arg in "\$@"; do
  case "\$arg" in
    *vendor/sub*) is_sub=1 ;;
    rev-parse) is_rp=1 ;;
    HEAD) is_head=1 ;;
  esac
done
if [ "\$is_sub" = 1 ] && [ "\$is_rp" = 1 ] && [ "\$is_head" = 1 ]; then
  kill -TERM \$\$
fi
exec "$REAL_GIT" "\$@"
EOF
chmod +x "$SIG_BIN/git"
(
  cd "$SUB_HOST" || exit 2
  PATH="$SIG_BIN:$PATH" bash "$ST" prepare --purpose full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1
)
[ "$?" -ne 0 ] && ok || bad "t3 prepare exited 0 despite SIGTERM on submodule rev-parse HEAD!"

UNB_HOST="$TMP/t3-unborn-host"
mkdir -p "$UNB_HOST/nested-unb"
(
  cd "$UNB_HOST" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name t
  printf 'h1\n' > h.txt && git add h.txt && git commit -qm h1
  git switch -qc feat/unb
  printf 'h2\n' >> h.txt && git commit -qam h2
  (cd nested-unb && git init -q -b main .)
  printf 'u1\n' > nested-unb/x.txt
  err_u=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER" 2>&1 >/dev/null)
  rc_u=$?
  [ "$rc_u" -eq 0 ] && ! printf '%s' "$err_u" | grep -q "fatal: Needed a single revision"
) && ok || bad "t3 prepare leaked unborn stderr or failed on unborn nested gitdir"

# --- 9. Low-ROI edge-case known-risk gate (accept-risk, v1.1.0) ---
RK_REPO="$TMP/t3-risk-repo"
mkdir -p "$RK_REPO" && (
  cd "$RK_REPO" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name t
  printf 'a\n' > app.txt
  printf '# REVIEW\n\n## keep-invariant\nKeep invariant.\n' > REVIEW.md
  git add . && git commit -qm base
  git switch -qc feat/risk
  printf 'b\n' >> app.txt && git commit -qam change1

  F_P1="$TMP/rk-p1.json"
  cat > "$F_P1" <<'EOF'
{
  "summary": "Has P1",
  "verdict": "findings",
  "findings": [{
    "severity": "P1", "reopens": "", "title": "Real P1 bug", "location": "app.txt:2",
    "pattern": "broken check", "still_wrong": "", "instances": ["app.txt:2"],
    "fix": "fix check", "prevent": "add test"
  }],
  "step_back": [], "out_of_scope": []
}
EOF
  F_P2_TWO="$TMP/rk-p2-two.json"
  cat > "$F_P2_TWO" <<'EOF'
{
  "summary": "Two edge-case P2s",
  "verdict": "findings",
  "findings": [
    {
      "severity": "P2", "reopens": "", "title": "Rare race edge case A", "location": "app.txt:1",
      "pattern": "edge A", "still_wrong": "", "instances": ["app.txt:1"],
      "fix": "complex lock", "prevent": "stress test"
    },
    {
      "severity": "P2", "reopens": "", "title": "Rare race edge case B", "location": "app.txt:2",
      "pattern": "edge B", "still_wrong": "", "instances": ["app.txt:2"],
      "fix": "refactor state", "prevent": "unit test"
    }
  ],
  "step_back": [], "out_of_scope": []
}
EOF
  F_P2_ONE="$TMP/rk-p2-one.json"
  cat > "$F_P2_ONE" <<'EOF'
{
  "summary": "One edge-case P2",
  "verdict": "findings",
  "findings": [{
    "severity": "P2", "reopens": "", "title": "Rare incremental edge case", "location": "app.txt:3",
    "pattern": "edge C", "still_wrong": "", "instances": ["app.txt:3"],
    "fix": "rewrite", "prevent": "guard"
  }],
  "step_back": [], "out_of_scope": []
}
EOF

  run_single_round() {
    _purp="$1"; _mode="$2"; _infile="$3"; _since="${4:-}"
    _po=$(bash "$ST" prepare --purpose "$_purp" --mode "$_mode" --base main ${_since:+--since "$_since"} --slots s1 --owner "$OWNER") || return 2
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 2
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t-$_purp-$$" --child-thread-id "ct-$_purp-$$" >/dev/null || return 2
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t-$_purp-$$" --input "$_infile" >/dev/null || return 2
    bash "$ST" finish "$_rd"
  }

  # 9a. P1 round MUST emit RISK_ACCEPTABLE=0 and reject accept-risk fail-closed
  out_r1=$(run_single_round initial-full full "$F_P1")
  [ "$(printf '%s\n' "$out_r1" | kv RISK_ACCEPTABLE)" = "0" ] || exit 11
  bash "$ST" accept-risk deadbeef00000000 --all --base main --reason "should fail on P1" >/dev/null 2>&1 && exit 12

  # 9b. P2-only full round: partial accept -> fix-remaining + NEXT_RISK_FP; stale FP rejected across rounds on same HEAD
  printf 'c\n' >> app.txt && git commit -qam fix_p1
  out_r2=$(run_single_round full full "$F_P2_TWO")
  [ "$(printf '%s\n' "$out_r2" | kv RISK_ACCEPTABLE)" = "1" ] || exit 13
  rcls=$(printf '%s\n' "$out_r2" | kv RISK_CLASSES)
  rfp2=$(printf '%s\n' "$out_r2" | kv RISK_FP)
  c_first="${rcls%%,*}"; c_second="${rcls#*,}"
  [ -n "$rfp2" ] && [ -n "$c_first" ] && [ -n "$c_second" ] && [ "$c_first" != "$c_second" ] || exit 14

  # P1-1 regression: a newer round on the SAME HEAD invalidates the prior round's RISK_FP!
  out_r2b=$(run_single_round full full "$F_P2_TWO")
  rcls2b=$(printf '%s\n' "$out_r2b" | kv RISK_CLASSES)
  rfp2b=$(printf '%s\n' "$out_r2b" | kv RISK_FP)
  c_first="${rcls2b%%,*}"; c_second="${rcls2b#*,}"
  [ "$rfp2b" != "$rfp2" ] || exit 50
  bash "$ST" accept-risk "$rfp2" --all --base main --reason "stale round FP must fail" >/dev/null 2>&1 && exit 51

  # Reject empty reason & unknown class ID
  bash "$ST" accept-risk "$rfp2b" --classes "$c_first" --base main --reason "   " >/dev/null 2>&1 && exit 15
  bash "$ST" accept-risk "$rfp2b" --classes "C999" --base main --reason "bad id" >/dev/null 2>&1 && exit 16

  # Partial accept returns NEXT_RISK_FP; old FP cannot accept remaining
  out_part=$(bash "$ST" accept-risk "$rfp2b" --classes "$c_first" --base main --reason "罕见边界，仅极低概率提示重试") || exit 17
  [ "$(printf '%s\n' "$out_part" | kv NEXT_ACTION)" = "fix-remaining" ] || exit 18
  [ "$(printf '%s\n' "$out_part" | kv REMAINING_RISK_CLASSES)" = "$c_second" ] || exit 19
  next_rfp=$(printf '%s\n' "$out_part" | kv NEXT_RISK_FP)
  [ -n "$next_rfp" ] && [ "$next_rfp" != "$rfp2b" ] || exit 52

  # Idempotent replay of exact same partial call returns same NEXT_RISK_FP without duplicating ledger
  ledger_p=$(bash "$ST" paths | kv LEDGER)
  l_before=$(wc -l < "$ledger_p")
  out_part_rep=$(bash "$ST" accept-risk "$rfp2b" --classes "$c_first" --base main --reason "罕见边界，仅极低概率提示重试") || exit 53
  [ "$(printf '%s\n' "$out_part_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 54
  [ "$(printf '%s\n' "$out_part_rep" | kv NEXT_RISK_FP)" = "$next_rfp" ] || exit 55
  [ "$(wc -l < "$ledger_p")" = "$l_before" ] || exit 56

  # Duplicate accept of already-accepted class under NEXT_RISK_FP fails closed
  bash "$ST" accept-risk "$next_rfp" --classes "$c_first" --base main --reason "dup" >/dev/null 2>&1 && exit 20

  # Drift check: dirtying tree blocks accept-risk
  printf 'tmp\n' > dirty-untracked.txt
  bash "$ST" accept-risk "$next_rfp" --classes "$c_second" --base main --reason "dirty tree" >/dev/null 2>&1 && exit 21
  rm -f dirty-untracked.txt

  # P2-3 regression: unreadable ledger MUST abort before overwriting ledger!
  chmod 000 "$ledger_p"
  bash "$ST" accept-risk "$next_rfp" --all --base main --reason "unreadable ledger" >/dev/null 2>&1
  rc_unr=$?
  chmod 644 "$ledger_p"
  [ "$rc_unr" -ne 0 ] || exit 57
  [ "$(wc -l < "$ledger_p")" = "$l_before" ] || exit 58

  # Accept remaining class on full round -> CLEAN_STREAK=2, NEXT_ACTION=converged, mark-converged succeeds!
  out_full=$(bash "$ST" accept-risk "$next_rfp" --all --base main --reason "用户确认已知风险，不再复审") || exit 22
  [ "$(printf '%s\n' "$out_full" | kv NEXT_ACTION)" = "converged" ] || exit 23
  [ "$(printf '%s\n' "$out_full" | kv CLEAN_STREAK)" = "2" ] || exit 24
  bash "$ST" mark-converged --base main >/dev/null || exit 25
  grep -q "accepted-risk.*$c_first" "$ledger_p" || exit 26
  grep -q "accepted-risk.*$c_second" "$ledger_p" || exit 27

  # 9c. P2-only post-rebase-confirmation round preserves prior convergence record for mark-converged --post-rebase!
  out_pr=$(run_single_round post-rebase-confirmation full "$F_P2_ONE")
  [ "$(printf '%s\n' "$out_pr" | kv RISK_ACCEPTABLE)" = "1" ] || exit 28
  rfp_pr=$(printf '%s\n' "$out_pr" | kv RISK_FP)
  out_pr_acc=$(bash "$ST" accept-risk "$rfp_pr" --all --base main --reason "post-rebase 低 ROI 边界确认") || exit 29
  [ "$(printf '%s\n' "$out_pr_acc" | kv NEXT_ACTION)" = "converged" ] || exit 30
  bash "$ST" mark-converged --post-rebase --base main >/dev/null || exit 31

  # 9d. P2-only incremental round -> CLEAN_STREAK=1, NEXT_ACTION=confirmation-full; NOT preempted by lowered ROUND_CAP (P2-5)!
  prev_h=$(git rev-parse HEAD)
  printf 'd\n' >> app.txt && git commit -qam change2
  out_inc=$(run_single_round incremental incremental "$F_P2_ONE" "$prev_h")
  [ "$(printf '%s\n' "$out_inc" | kv RISK_ACCEPTABLE)" = "1" ] || exit 32
  rfp_inc=$(printf '%s\n' "$out_inc" | kv RISK_FP)
  out_inc_acc=$(bash "$ST" accept-risk "$rfp_inc" --all --base main --reason "增量轮已知风险") || exit 33
  [ "$(printf '%s\n' "$out_inc_acc" | kv NEXT_ACTION)" = "confirmation-full" ] || exit 34
  [ "$(printf '%s\n' "$out_inc_acc" | kv CLEAN_STREAK)" = "1" ] || exit 35
  # Even if dirty_since_step_back >= CR_LOOP_ROUND_CAP (e.g. cap lowered to 1), next MUST return confirmation-full!
  out_nxt=$(CR_LOOP_ROUND_CAP=1 bash "$ST" next --base main)
  [ "$(printf '%s\n' "$out_nxt" | kv PURPOSE)" = "confirmation-full" ] || exit 36
  [ "$(printf '%s\n' "$out_nxt" | kv MODE)" = "full" ] || exit 37

  # P1-2 regression: generated prompt explicitly scopes accepted-risk exemption & requires reopening on P0/P1 escalation
  po_p=$(bash "$ST" prepare --purpose confirmation-full --mode full --base main --slots s1 --owner "$OWNER") || exit 59
  rd_p=$(printf '%s\n' "$po_p" | kv ROUND_DIR)
  grep -q "skip ONLY within the exact user-confirmed instances" "$rd_p/prompt.md" || exit 60
  grep -q "escalate severity" "$rd_p/prompt.md" || exit 61
  bash "$ST" cancel-round "$rd_p" --owner "$OWNER" --reason "prompt check done" >/dev/null || exit 62

  # 9e. P2-only full round WITH unapproved rule-file edit MUST NOT bypass 4h needs-human; replay & next preserve needs-human (P2-4)!
  printf '# REVIEW\n\n## changed-rule\nRewritten rule.\n' > REVIEW.md
  git commit -qam edit_rule
  out_rl=$(run_single_round full full "$F_P2_ONE")
  [ "$(printf '%s\n' "$out_rl" | kv RISK_ACCEPTABLE)" = "1" ] || exit 38
  rfp_rl=$(printf '%s\n' "$out_rl" | kv RISK_FP)
  out_rl_acc=$(bash "$ST" accept-risk "$rfp_rl" --all --base main --reason "接受 P2 但规则改动仍需人批") || exit 39
  [ "$(printf '%s\n' "$out_rl_acc" | kv NEXT_ACTION)" = "needs-human" ] || exit 40
  rfp=$(printf '%s\n' "$out_rl_acc" | kv RULES_FP)
  [ -n "$rfp" ] || exit 41
  # Idempotent retry returns the exact same NEXT_ACTION=needs-human & RULES_FP, and next reports PURPOSE=needs-human!
  out_rl_rep=$(bash "$ST" accept-risk "$rfp_rl" --all --base main --reason "接受 P2 但规则改动仍需人批") || exit 63
  [ "$(printf '%s\n' "$out_rl_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 64
  [ "$(printf '%s\n' "$out_rl_rep" | kv NEXT_ACTION)" = "needs-human" ] || exit 65
  [ "$(printf '%s\n' "$out_rl_rep" | kv RULES_FP)" = "$rfp" ] || exit 66
  out_nxt_nh=$(bash "$ST" next --base main)
  [ "$(printf '%s\n' "$out_nxt_nh" | kv PURPOSE)" = "needs-human" ] || exit 67
  [ "$(printf '%s\n' "$out_nxt_nh" | kv RULES_FP)" = "$rfp" ] || exit 68
  # mark-converged MUST still fail before ack-rules
  bash "$ST" mark-converged --base main >/dev/null 2>&1 && exit 42
  out_ack=$(bash "$ST" ack-rules "$rfp" --base main "user approved rule edit") || exit 43
  [ "$(printf '%s\n' "$out_ack" | kv CLEAN_STREAK)" = "2" ] || exit 44
  bash "$ST" mark-converged --base main >/dev/null || exit 45
)
expect "section 9 accept-risk state machine (P1 reject, stale FP, partial+replay, unreadable ledger, full converge, post-rebase, incremental+cap->confirm-full, scoped prompt, rule gate+replay)" "0" "$?"

# --- 10. Anti-loop v1.2.0 guards (confirmation-full scope & CONFIRMATION_NEW_P2_ONLY, per-class reopen breaker, hard MAX_ROUNDS, diagnose, config knobs) ---
(
  set +e
  export T3_CR_LOOP_CONFIG="$TMP/u10-default.json"
  R10="$TMP/repo-antiloop"
  mkdir -p "$R10" && cd "$R10" || exit 1
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Test
  printf 'base\n' > app.txt
  git add app.txt && git commit -qm base
  git checkout -q -b feat/antiloop
  printf 'v1\n' >> app.txt && git commit -qam v1

  F_CLEAN10="$TMP/a10-clean.json"
  F_P1_10="$TMP/a10-p1.json"
  F_P2_NEW="$TMP/a10-p2-new.json"
  F_P2_REO_C1="$TMP/a10-p2-reo-c1.json"
  F_P1_REO_C1="$TMP/a10-p1-reo-c1.json"
  F_P2_TWO_C1="$TMP/a10-p2-two-c1.json"
  cat > "$F_CLEAN10" <<'JSON'
{"summary":"clean","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P1_10" <<'JSON'
{"summary":"p1","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Core invariant bug","location":"app.txt:2","pattern":"bad state","still_wrong":"","instances":["app.txt:2"],"fix":"fix state","prevent":"unit test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P2_NEW" <<'JSON'
{"summary":"new p2","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Marginal edge polish","location":"app.txt:2","pattern":"rare edge","still_wrong":"","instances":["app.txt:2"],"fix":"add guard","prevent":"test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P2_REO_C1" <<'JSON'
{"summary":"reopen c1 p2","verdict":"findings","findings":[{"severity":"P2","reopens":"C1","title":"Still missing site","location":"app.txt:2","pattern":"bad state","still_wrong":"callsite 2 missed","instances":["app.txt:2"],"fix":"centralize","prevent":"guard test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P1_REO_C1" <<'JSON'
{"summary":"reopen c1 p1","verdict":"findings","findings":[{"severity":"P1","reopens":"C1","title":"Core invariant bug","location":"app.txt:2","pattern":"bad state","still_wrong":"still broken","instances":["app.txt:2"],"fix":"centralize","prevent":"guard test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P2_TWO_C1" <<'JSON'
{"summary":"reopen c1 + new p2","verdict":"findings","findings":[{"severity":"P2","reopens":"C1","title":"Still missing site","location":"app.txt:2","pattern":"bad state","still_wrong":"callsite 2","instances":["app.txt:2"],"fix":"centralize","prevent":"guard test"},{"severity":"P2","reopens":"","title":"Second p2","location":"app.txt:3","pattern":"edge","still_wrong":"","instances":["app.txt:3"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON

  run_r10() { # purpose mode file [since]
    local p="$1" m="$2" f="$3" s="${4:-}"
    local po rd
    po=$(bash "$ST" prepare --purpose "$p" --mode "$m" --base main ${s:+--since "$s"} --slots s1 --owner "$OWNER") || return 9
    rd=$(printf '%s\n' "$po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 9
    bash "$ST" record-dispatch "$rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t10-$rd" --child-thread-id "ct10-$rd" >/dev/null || return 9
    bash "$ST" record-result "$rd" --slot s1 --attempt 1 --owner "$OWNER" --input "$f" >/dev/null || return 9
    bash "$ST" finish "$rd" --merged "$f"
  }

  # 10a. confirmation-full prompt scope + CONFIRMATION_NEW_P2_ONLY
  bash "$ST" init >/dev/null || exit 10
  run_r10 initial-full full "$F_CLEAN10" >/dev/null || exit 11
  po_cf=$(bash "$ST" prepare --purpose confirmation-full --mode full --base main --slots s1 --owner "$OWNER") || exit 12
  rd_cf=$(printf '%s\n' "$po_cf" | kv ROUND_DIR)
  grep -q "CONVERGENCE VERIFICATION ONLY" "$rd_cf/prompt.md" || exit 13
  grep -q "Do NOT hunt for brand-new low-ROI P2 nitpicks" "$rd_cf/prompt.md" || exit 14
  bash "$ST" claim-slot "$rd_cf" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 15
  bash "$ST" record-dispatch "$rd_cf" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t10-cf" --child-thread-id "ct10-cf" >/dev/null || exit 16
  bash "$ST" record-result "$rd_cf" --slot s1 --attempt 1 --owner "$OWNER" --input "$F_P2_NEW" >/dev/null || exit 17
  out_cf=$(bash "$ST" finish "$rd_cf" --merged "$F_P2_NEW") || exit 18
  [ "$(printf '%s\n' "$out_cf" | kv CONFIRMATION_NEW_P2_ONLY)" = "1" ] || exit 19
  [ "$(printf '%s\n' "$out_cf" | kv RISK_ACCEPTABLE)" = "1" ] || exit 20
  # Diagnose on confirmation-full brand-new P2s reports late-p2-zeno-loop
  out_diag_p2=$(bash "$ST" diagnose) || exit 21
  [ "$(printf '%s\n' "$out_diag_p2" | kv DIAGNOSIS)" = "late-p2-zeno-loop" ] || exit 22
  [ "$(printf '%s\n' "$out_diag_p2" | kv CONFIRMATION_NEW_P2_ROUNDS)" = "1" ] || exit 23
  [ "$(printf '%s\n' "$out_diag_p2" | kv RISK_ACCEPTABLE)" = "1" ] || exit 24
  # Reopened P2 on confirmation-full -> CONFIRMATION_NEW_P2_ONLY=0; P1 on confirmation-full -> CONFIRMATION_NEW_P2_ONLY=0
  out_cf_reo=$(run_r10 confirmation-full full "$F_P2_REO_C1") || exit 25
  [ "$(printf '%s\n' "$out_cf_reo" | kv CONFIRMATION_NEW_P2_ONLY)" = "0" ] || exit 26
  out_cf_p1=$(run_r10 confirmation-full full "$F_P1_10") || exit 27
  [ "$(printf '%s\n' "$out_cf_p1" | kv CONFIRMATION_NEW_P2_ONLY)" = "0" ] || exit 28

  # 10b. Per-class reopen circuit breaker (CR_LOOP_MAX_CLASS_REOPENS=2) with high ROUND_CAP=5
  git checkout -q -b feat/reopen-breaker main
  printf 'r1\n' >> app.txt && git commit -qam r1
  bash "$ST" init >/dev/null || exit 30
  out_rb1=$(run_r10 initial-full full "$F_P1_10") || exit 31
  [ "$(printf '%s\n' "$out_rb1" | kv NEW_CLASSES)" = "C1" ] || exit 32
  # 1st reopen -> not breached yet (dsb=2 < 5, reopens=1 < 2)
  h1=$(git rev-parse HEAD); printf 'r2\n' >> app.txt && git commit -qam r2
  out_rb2=$(CR_LOOP_ROUND_CAP=5 run_r10 incremental incremental "$F_P1_REO_C1" "$h1") || exit 33
  [ -z "$(printf '%s\n' "$out_rb2" | kv REOPEN_BREACHED)" ] || exit 34
  h2=$(git rev-parse HEAD); printf 'r3\n' >> app.txt && git commit -qam r3
  nx_pre=$(CR_LOOP_ROUND_CAP=5 bash "$ST" next --base main) || exit 35
  [ "$(printf '%s\n' "$nx_pre" | kv PURPOSE)" = "incremental" ] || exit 36
  # 2nd reopen -> REOPEN_BREACHED=C1(2) triggers step-back early even though dsb=3 < ROUND_CAP=5!
  out_rb3=$(CR_LOOP_ROUND_CAP=5 run_r10 incremental incremental "$F_P1_REO_C1" "$h2") || exit 37
  [ "$(printf '%s\n' "$out_rb3" | kv REOPEN_BREACHED)" = "C1(2)" ] || exit 38
  h3=$(git rev-parse HEAD); printf 'r4\n' >> app.txt && git commit -qam r4
  nx_sb=$(CR_LOOP_ROUND_CAP=5 bash "$ST" next --base main) || exit 39
  [ "$(printf '%s\n' "$nx_sb" | kv PURPOSE)" = "step-back" ] || exit 40
  [ "$(printf '%s\n' "$nx_sb" | kv PROFILE)" = "council" ] || exit 41
  [ "$(printf '%s\n' "$nx_sb" | kv REOPEN_BREACHED)" = "C1(2)" ] || exit 42
  # CR_LOOP_MAX_CLASS_REOPENS=0 disables per-class breaker
  [ "$(CR_LOOP_ROUND_CAP=5 CR_LOOP_MAX_CLASS_REOPENS=0 bash "$ST" next --base main | kv PURPOSE)" = "incremental" ] || exit 43
  # step-back prompt injects REOPEN_BREACHED and forbids per-callsite guard patches
  po_sb=$(bash "$ST" prepare --purpose step-back --mode step-back --base main --slots s1 --owner "$OWNER") || exit 44
  rd_sb=$(printf '%s\n' "$po_sb" | kv ROUND_DIR)
  grep -q "PER-CLASS REOPEN BREAKER TRIGGERED: C1(2)" "$rd_sb/prompt.md" || exit 45
  grep -q "FORBID per-callsite guard patches" "$rd_sb/prompt.md" || exit 46
  bash "$ST" claim-slot "$rd_sb" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 47
  bash "$ST" record-dispatch "$rd_sb" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t10-sb" --child-thread-id "ct10-sb" >/dev/null || exit 48
  bash "$ST" record-result "$rd_sb" --slot s1 --attempt 1 --owner "$OWNER" --input "$F_P1_REO_C1" >/dev/null || exit 49
  out_sb_fin=$(bash "$ST" finish "$rd_sb" --merged "$F_P1_REO_C1") || exit 50
  # After step-back finishes dirty: STEP_BACK_REOPEN_BREACHED preserves trigger snapshot (C1(2)) while REOPEN_BREACHED resets for post-step-back verification!
  [ "$(printf '%s\n' "$out_sb_fin" | kv STEP_BACK_REOPEN_BREACHED)" = "C1(2)" ] || exit 51
  [ -z "$(printf '%s\n' "$out_sb_fin" | kv REOPEN_BREACHED)" ] || exit 101
  h4=$(git rev-parse HEAD); printf 'r5\n' >> app.txt && git commit -qam r5
  nx_after_sb=$(CR_LOOP_ROUND_CAP=5 bash "$ST" next --base main) || exit 52
  [ "$(printf '%s\n' "$nx_after_sb" | kv PURPOSE)" = "incremental" ] || exit 53
  # Two more reopens of C1 after step-back -> finish ALREADY emits STOP_REQUIRED=1 + STOP_REASON=class-reopen-exhausted BEFORE editing code!
  run_r10 incremental incremental "$F_P2_REO_C1" "$h4" >/dev/null || exit 54
  h5=$(git rev-parse HEAD); printf 'r6\n' >> app.txt && git commit -qam r6
  out_exh=$(CR_LOOP_ROUND_CAP=5 CR_LOOP_MAX_ROUNDS=20 run_r10 incremental incremental "$F_P2_TWO_C1" "$h5") || exit 55
  [ "$(printf '%s\n' "$out_exh" | kv REOPEN_BREACHED)" = "C1(2)" ] || exit 56
  [ "$(printf '%s\n' "$out_exh" | kv STOP_REQUIRED)" = "1" ] || exit 102
  [ "$(printf '%s\n' "$out_exh" | kv STOP_REASON)" = "class-reopen-exhausted" ] || exit 103
  nx_exh=$(CR_LOOP_ROUND_CAP=5 CR_LOOP_MAX_ROUNDS=20 bash "$ST" next --base main) || exit 57
  [ "$(printf '%s\n' "$nx_exh" | kv PURPOSE)" = "stop" ] || exit 58
  [ "$(printf '%s\n' "$nx_exh" | kv STOP_REASON)" = "class-reopen-exhausted" ] || exit 59
  [ "$(printf '%s\n' "$nx_exh" | kv REOPEN_BREACHED)" = "C1(2)" ] || exit 60
  # Diagnose --base main detects whack-a-mole-reopens, validates live RISK_ACCEPTABLE=1, and rejects stale tree/SKIP_P3/base!
  out_diag_wm=$(bash "$ST" diagnose --base main) || exit 61
  [ "$(printf '%s\n' "$out_diag_wm" | kv DIAGNOSIS)" = "whack-a-mole-reopens" ] || exit 62
  [ "$(printf '%s\n' "$out_diag_wm" | kv RISK_ACCEPTABLE)" = "1" ] || exit 104
  printf '%s\n' "$out_diag_wm" | grep -q "TOP_REOPENED_CLASSES=C1(" || exit 63
  printf '%s\n' "$out_diag_wm" | grep -q "MAX_STEP_BACKS" && exit 64
  # Dirty working tree makes diagnose report RISK_ACCEPTABLE=0 (parity with accept-risk!)
  printf 'dirty\n' > diag-dirty.tmp
  out_diag_dirty=$(bash "$ST" diagnose --base main) || exit 105
  [ "$(printf '%s\n' "$out_diag_dirty" | kv RISK_ACCEPTABLE)" = "0" ] || exit 106
  rm -f diag-dirty.tmp
  # Mismatched SKIP_P3 makes diagnose report RISK_ACCEPTABLE=0
  [ "$(CR_LOOP_SKIP_P3=0 bash "$ST" diagnose --base main | kv RISK_ACCEPTABLE)" = "0" ] || exit 107
  # Mismatched --base makes diagnose report RISK_ACCEPTABLE=0
  [ "$(bash "$ST" diagnose --base HEAD | kv RISK_ACCEPTABLE)" = "0" ] || exit 108
  # Partial accept-risk on C1 clears C1 from REOPEN_BREACHED so remaining class can be fixed & verified
  rfp_exh=$(printf '%s\n' "$out_exh" | kv RISK_FP)
  bash "$ST" accept-risk "$rfp_exh" --classes C1 --base main --reason "用户接受 C1 已知边缘风险" >/dev/null || exit 65
  printf 'r7\n' >> app.txt && git commit -qam r7
  [ "$(CR_LOOP_ROUND_CAP=5 CR_LOOP_MAX_ROUNDS=20 bash "$ST" next --base main | kv PURPOSE)" = "incremental" ] || exit 66
  # Moved HEAD makes diagnose report RISK_ACCEPTABLE=0
  [ "$(bash "$ST" diagnose --base main | kv RISK_ACCEPTABLE)" = "0" ] || exit 109

  # 10c. Hard cycle round budget (CR_LOOP_MAX_ROUNDS) + step-back budget guard + finish STOP_REQUIRED + clean_streak=1 exemption + reset
  git checkout -q -b feat/max-rounds main
  printf 'm1\n' >> app.txt && git commit -qam m1
  bash "$ST" init >/dev/null || exit 70
  run_r10 initial-full full "$F_P2_NEW" >/dev/null || exit 71
  hm1=$(git rev-parse HEAD); printf 'm2\n' >> app.txt && git commit -qam m2
  run_r10 incremental incremental "$F_P2_NEW" "$hm1" >/dev/null || exit 72
  hm2=$(git rev-parse HEAD); printf 'm3\n' >> app.txt && git commit -qam m3
  out_m3=$(CR_LOOP_MAX_ROUNDS=3 CR_LOOP_ROUND_CAP=10 run_r10 incremental incremental "$F_P2_NEW" "$hm2") || exit 73
  # finish on round 3 with MAX_ROUNDS=3 ALREADY emits STOP_REQUIRED=1 BEFORE any step 5 edit!
  [ "$(printf '%s\n' "$out_m3" | kv STOP_REQUIRED)" = "1" ] || exit 110
  [ "$(printf '%s\n' "$out_m3" | kv STOP_REASON)" = "max-rounds-reached" ] || exit 111
  # Step-back budget guard: with MAX_ROUNDS=4 and ROUND_CAP=3, 3 dirty rounds leave only 1 round (insufficient for step-back+verify) -> stop!
  nx_sbg=$(CR_LOOP_MAX_ROUNDS=4 CR_LOOP_ROUND_CAP=3 bash "$ST" next --base main) || exit 112
  [ "$(printf '%s\n' "$nx_sbg" | kv PURPOSE)" = "stop" ] || exit 113
  [ "$(printf '%s\n' "$nx_sbg" | kv STOP_REASON)" = "max-rounds-reached" ] || exit 114
  # 3 dirty rounds reached with CR_LOOP_MAX_ROUNDS=3 -> STOP_REASON=max-rounds-reached!
  nx_mr=$(CR_LOOP_MAX_ROUNDS=3 CR_LOOP_ROUND_CAP=10 bash "$ST" next --base main) || exit 74
  [ "$(printf '%s\n' "$nx_mr" | kv PURPOSE)" = "stop" ] || exit 75
  [ "$(printf '%s\n' "$nx_mr" | kv STOP_REASON)" = "max-rounds-reached" ] || exit 76
  [ "$(printf '%s\n' "$nx_mr" | kv ROUNDS_IN_CYCLE)" = "3/3" ] || exit 77
  # CR_LOOP_MAX_ROUNDS=0 disables hard round budget
  [ "$(CR_LOOP_MAX_ROUNDS=0 CR_LOOP_ROUND_CAP=10 bash "$ST" next --base main | kv PURPOSE)" = "full" ] || exit 78
  # When round 4 finishes CLEAN (cs=1), CR_LOOP_MAX_ROUNDS=4 STILL allows 1 confirmation-full to finish converging!
  hm3=$(git rev-parse HEAD); printf 'm4\n' >> app.txt && git commit -qam m4
  run_r10 incremental incremental "$F_CLEAN10" "$hm3" >/dev/null || exit 79
  [ "$(CR_LOOP_MAX_ROUNDS=4 CR_LOOP_ROUND_CAP=10 bash "$ST" next --base main | kv PURPOSE)" = "confirmation-full" ] || exit 80
  run_r10 confirmation-full full "$F_CLEAN10" >/dev/null || exit 81
  bash "$ST" mark-converged --base main >/dev/null || exit 82
  # New cycle after mark-converged resets rounds_in_cycle=0 -> initial-full even with CR_LOOP_MAX_ROUNDS=3
  printf 'm5\n' >> app.txt && git commit -qam m5
  [ "$(CR_LOOP_MAX_ROUNDS=3 bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 83

  # 10d. P3 filtering in reopen breaker & CONFIRMATION_NEW_P2_ONLY + pure read-only diagnose + needs-human accounting
  F_P3_NEW="$TMP/a10-p3-new.json"
  F_P3_REO_C1="$TMP/a10-p3-reo-c1.json"
  F_P2_PLUS_P3REO="$TMP/a10-p2-plus-p3reo.json"
  cat > "$F_P3_NEW" <<'JSON'
{"summary":"p3 only","verdict":"findings","findings":[{"severity":"P3","reopens":"","title":"Minor style note","location":"app.txt:2","pattern":"minor","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P3_REO_C1" <<'JSON'
{"summary":"p3 reopen","verdict":"findings","findings":[{"severity":"P3","reopens":"C1","title":"Minor style note","location":"app.txt:2","pattern":"minor","still_wrong":"still","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P2_PLUS_P3REO" <<'JSON'
{"summary":"new p2 + skipped p3 reopen","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"New p2","location":"app.txt:2","pattern":"edge","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"},{"severity":"P3","reopens":"C1","title":"Minor style note","location":"app.txt:2","pattern":"minor","still_wrong":"still","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  # Pure read-only diagnose on uninitialized branch creates ZERO state dir or files!
  git checkout -q -b feat/p3-and-readonly main
  printf 'p1\n' >> app.txt && git commit -qam p1
  sdir_ro="$(git rev-parse --git-common-dir)/t3-cr-loop/feat__p3-and-readonly"
  out_ro=$(bash "$ST" diagnose --base main) || exit 115
  [ "$(printf '%s\n' "$out_ro" | kv STATE_STATUS)" = "uninitialized" ] || exit 116
  [ ! -e "$sdir_ro" ] || exit 117
  # Under SKIP_P3=1, two P3 reopens of C1 do NOT trigger REOPEN_BREACHED, and a skipped P3 reopen does NOT suppress CONFIRMATION_NEW_P2_ONLY=1!
  bash "$ST" init >/dev/null || exit 118
  run_r10 initial-full full "$F_P3_NEW" >/dev/null || exit 119
  run_r10 confirmation-full full "$F_P3_REO_C1" >/dev/null || exit 120
  out_p2p3=$(run_r10 confirmation-full full "$F_P2_PLUS_P3REO") || exit 121
  [ -z "$(printf '%s\n' "$out_p2p3" | kv REOPEN_BREACHED)" ] || exit 122
  [ "$(printf '%s\n' "$out_p2p3" | kv CONFIRMATION_NEW_P2_ONLY)" = "1" ] || exit 123
  # Under SKIP_P3=0, pure new P3 (P2=0) does NOT set CONFIRMATION_NEW_P2_ONLY=1!
  out_p3only=$(CR_LOOP_SKIP_P3=0 run_r10 confirmation-full full "$F_P3_NEW") || exit 124
  [ "$(printf '%s\n' "$out_p3only" | kv CONFIRMATION_NEW_P2_ONLY)" = "0" ] || exit 125
  [ "$(printf '%s\n' "$out_p3only" | kv RISK_ACCEPTABLE)" = "1" ] || exit 126
  # Pending transaction reported read-only by diagnose without mutating/deleting pending.tx!
  printf 'tx_kind=finish\n' > "$sdir_ro/pending.tx"
  out_ptx=$(bash "$ST" diagnose --base main) || exit 127
  [ "$(printf '%s\n' "$out_ptx" | kv STATE_STATUS)" = "pending-tx-recovery-needed" ] || exit 128
  [ "$(printf '%s\n' "$out_ptx" | kv PENDING_TX)" = "1" ] || exit 129
  [ "$(printf '%s\n' "$out_ptx" | kv RISK_ACCEPTABLE)" = "0" ] || exit 130
  [ -f "$sdir_ro/pending.tx" ] || exit 131
  rm -f "$sdir_ro/pending.tx"
  # needs-human counted in PENDING_HUMAN_ROUNDS (not CLEAN_ROUNDS) until ack-rules succeeds!
  git checkout -q main
  printf '# REVIEW\n\n## r\nOriginal rule.\n' > REVIEW.md
  git add REVIEW.md && git commit -qam base_rule
  git checkout -q -b feat/diag-nh main
  printf '# REVIEW\n\n## r\nChanged rule.\n' > REVIEW.md
  git commit -qam rewrite_rule_on_branch
  bash "$ST" init >/dev/null || exit 132
  out_nh10=$(run_r10 initial-full full "$F_CLEAN10") || exit 133
  [ "$(printf '%s\n' "$out_nh10" | kv VERDICT)" = "needs-human" ] || exit 134
  rfp_nh10=$(printf '%s\n' "$out_nh10" | kv RULES_FP)
  out_dnh1=$(bash "$ST" diagnose --base main) || exit 135
  [ "$(printf '%s\n' "$out_dnh1" | kv CLEAN_ROUNDS)" = "0" ] || exit 136
  [ "$(printf '%s\n' "$out_dnh1" | kv PENDING_HUMAN_ROUNDS)" = "1" ] || exit 137
  bash "$ST" ack-rules "$rfp_nh10" --base main "approved" >/dev/null || exit 138
  out_dnh2=$(bash "$ST" diagnose --base main) || exit 139
  [ "$(printf '%s\n' "$out_dnh2" | kv CLEAN_ROUNDS)" = "1" ] || exit 140
  [ "$(printf '%s\n' "$out_dnh2" | kv PENDING_HUMAN_ROUNDS)" = "0" ] || exit 141

  # 10e. config-set / config-show / init knob persistence for maxRounds & maxClassReopens
  CFG10="$TMP/cfg10.json"
  cat > "$CFG10" <<'JSON'
{
  "version": 1,
  "authorizedProviders": ["codex"],
  "defaultReviewer": {"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"high"},
  "council": {"effortMode":"per-model","reviewers":[{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"high"}]},
  "knobs": {"roundCap":4,"maxStepBacks":2,"maxRounds":10,"maxClassReopens":3,"skipP3":true,"requireRebased":true,"prAutoRebase":true}
}
JSON
  T3_CR_LOOP_CONFIG="$TMP/u10.json" bash "$ST" config-set --file "$CFG10" >/dev/null || exit 90
  cs10=$(T3_CR_LOOP_CONFIG="$TMP/u10.json" bash "$ST" config-show) || exit 91
  [ "$(printf '%s\n' "$cs10" | kv KNOB_maxRounds)" = "10" ] || exit 92
  [ "$(printf '%s\n' "$cs10" | kv KNOB_maxClassReopens)" = "3" ] || exit 93
  in10=$(T3_CR_LOOP_CONFIG="$TMP/u10.json" bash "$ST" init) || exit 94
  [ "$(printf '%s\n' "$in10" | kv MAX_ROUNDS)" = "10" ] || exit 95
  [ "$(printf '%s\n' "$in10" | kv MAX_CLASS_REOPENS)" = "3" ] || exit 96
)
expect "section 10 anti-loop v1.2.0 guards (confirmation-full scope + new-P2 flag, per-class reopen breaker + step-back reset + partial accept-risk, hard MAX_ROUNDS + clean confirm exemption + cycle reset, diagnose, config knobs)" "0" "$?"

# --- 11. v1.3.0 Tiered testing & Step 8 Final Full Verification closed-loop safety ---
(
  R11="$TMP/repo11"
  mkdir -p "$R11"
  cd "$R11" || exit 1
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Tester
  printf 'v0\n' > app.txt
  git add app.txt && git commit -qm base
  git checkout -q -b feat/step8-final-verify
  printf 'v1\n' >> app.txt && git commit -qam feat_v1

  F_CLEAN11="$TMP/clean11.json"
  cat > "$F_CLEAN11" <<'JSON'
{"summary":"Clean.","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}
JSON

  run_r11() {
    _p="$1"; _m="$2"; _f="$3"
    _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main --slots s1 --owner "$OWNER") || return 1
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 1
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t11-$_p-$$" --child-thread-id "ct11-$_p-$$" >/dev/null || return 1
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t11-$_p-$$" --input "$_f" >/dev/null || return 1
    bash "$ST" finish "$_rd" --merged "$_f"
  }

  bash "$ST" init >/dev/null || exit 10
  run_r11 initial-full full "$F_CLEAN11" >/dev/null || exit 11
  run_r11 confirmation-full full "$F_CLEAN11" >/dev/null || exit 12
  # Before mark-converged, next reports PURPOSE=converged with CONVERGENCE_RECORDED=0!
  nx_unrec=$(bash "$ST" next --base main) || exit 45
  [ "$(printf '%s\n' "$nx_unrec" | kv PURPOSE)" = "converged" ] || exit 46
  [ "$(printf '%s\n' "$nx_unrec" | kv CONVERGENCE_RECORDED)" = "0" ] || exit 47
  # verify-final-gate MUST fail when CONVERGENCE_RECORDED=0!
  if bash "$ST" verify-final-gate --base main >/dev/null 2>&1; then exit 49; fi
  bash "$ST" mark-converged --base main >/dev/null || exit 13

  # After mark-converged, next reports PURPOSE=converged with CONVERGENCE_RECORDED=1!
  nx_ok=$(bash "$ST" next --base main) || exit 14
  [ "$(printf '%s\n' "$nx_ok" | kv PURPOSE)" = "converged" ] || exit 15
  [ "$(printf '%s\n' "$nx_ok" | kv CONVERGENCE_RECORDED)" = "1" ] || exit 48

  # 11c. verify-final-gate unit tests (clean pass, dirty fail, --head drift fail, committed trailing-whitespace fail!)
  H11=$(git rev-parse HEAD)
  vfg_ok=$(bash "$ST" verify-final-gate --base main --head "$H11") || exit 50
  [ "$(printf '%s\n' "$vfg_ok" | kv FINAL_GATE_OK)" = "1" ] || exit 51
  [ "$(printf '%s\n' "$vfg_ok" | kv DIFF_CHECK)" = "clean" ] || exit 52
  # Dirty working tree fails verify-final-gate
  printf 'dirty\n' >> app.txt
  if bash "$ST" verify-final-gate --base main --head "$H11" >/dev/null 2>&1; then exit 53; fi
  git checkout -- app.txt
  # --head mismatch fails verify-final-gate
  if bash "$ST" verify-final-gate --base main --head 0000000000000000000000000000000000000000 >/dev/null 2>&1; then exit 54; fi

  # Simulate Step 8 Final Full Verification discovering a bug -> fix commit advances HEAD!
  printf 'step8_fix\n' >> app.txt && git commit -qam "fix: resolve Step 8 final verification issue"

  # Closed-loop invariant: next MUST invalidate convergence and route back to Step 3 review,
  # and mark-converged / verify-final-gate MUST fail closed until re-converged on the new HEAD!
  nx_after=$(bash "$ST" next --base main) || exit 16
  [ "$(printf '%s\n' "$nx_after" | kv PURPOSE)" != "converged" ] || exit 17
  [ "$(printf '%s\n' "$nx_after" | kv PURPOSE)" = "initial-full" ] || exit 18
  if bash "$ST" mark-converged --base main >/dev/null 2>&1; then
    exit 19
  fi
  if bash "$ST" verify-final-gate --base main >/dev/null 2>&1; then
    exit 55
  fi

  # Re-converging with two clean rounds on the new HEAD allows mark-converged again.
  run_r11 initial-full full "$F_CLEAN11" >/dev/null || exit 20
  run_r11 confirmation-full full "$F_CLEAN11" >/dev/null || exit 21
  bash "$ST" mark-converged --base main >/dev/null || exit 22
  nx_reconv=$(bash "$ST" next --base main) || exit 23
  [ "$(printf '%s\n' "$nx_reconv" | kv PURPOSE)" = "converged" ] || exit 24

  # 11b. Post-rebase confirmation resume: after mark-converged --post-rebase succeeds,
  # resuming on the exact same HEAD/base/SKIP_P3 (e.g. after a transient Step 8.1 env failure)
  # MUST return PURPOSE=converged (POST_REBASE_CONFIRMED=1) without an extra confirmation-full round,
  # while changing SKIP_P3 or advancing HEAD MUST invalidate it!
  git checkout -q main
  printf 'main_adv\n' >> main.txt && git add main.txt && git commit -qm main_adv
  NEW_BASE_SHA=$(git rev-parse main)
  git checkout -q feat/step8-final-verify
  git rebase -q main || exit 25
  bash "$ST" release-state set rel_pre_rebase_head=deadbeef rel_pinned_remote_head_sha=cafebabe rel_target_base_sha="$NEW_BASE_SHA" rel_rebased_in_8_0=1 >/dev/null || exit 26
  out_pr11=$(run_r11 post-rebase-confirmation full "$F_CLEAN11") || exit 27
  bash "$ST" mark-converged --post-rebase --base main >/dev/null || exit 28
  nx_pr_ok=$(bash "$ST" next --base main) || exit 29
  [ "$(printf '%s\n' "$nx_pr_ok" | kv PURPOSE)" = "converged" ] || exit 30
  [ "$(printf '%s\n' "$nx_pr_ok" | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 31
  # verify-final-gate succeeds on post-rebase confirmed HEAD with POST_REBASE_CONFIRMED=1!
  vfg_pr=$(bash "$ST" verify-final-gate --base main) || exit 56
  [ "$(printf '%s\n' "$vfg_pr" | kv FINAL_GATE_OK)" = "1" ] || exit 57
  [ "$(printf '%s\n' "$vfg_pr" | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 58
  # Changing SKIP_P3 must NOT reuse post-rebase convergence
  nx_pr_p3=$(CR_LOOP_SKIP_P3=0 bash "$ST" next --base main) || exit 32
  [ "$(printf '%s\n' "$nx_pr_p3" | kv PURPOSE)" != "converged" ] || exit 33
  # Legacy state (missing post_rebase_confirmed_skip_p3) MUST NOT misattribute a newer SKIP_P3=0
  # clean round's last_clean_skip_p3 to the older post_rebase_confirmed_round!
  sfile11="$(git rev-parse --git-common-dir)/t3-cr-loop/feat__step8-final-verify/state"
  grep -v '^post_rebase_confirmed_skip_p3=' "$sfile11" > "$sfile11.tmp" && mv "$sfile11.tmp" "$sfile11"
  # While latest_finished_round == post_rebase_confirmed_round and SKIP_P3=1, legacy fallback matches:
  nx_leg_ok=$(bash "$ST" next --base main) || exit 39
  [ "$(printf '%s\n' "$nx_leg_ok" | kv PURPOSE)" = "converged" ] || exit 40
  # After running ONE clean round with SKIP_P3=0 (advancing latest_finished_round), SKIP_P3=0 MUST NOT become converged!
  CR_LOOP_MAX_CYCLES=0 CR_LOOP_SKIP_P3=0 run_r11 initial-full full "$F_CLEAN11" >/dev/null || exit 41
  nx_leg_p3=$(CR_LOOP_MAX_CYCLES=0 CR_LOOP_SKIP_P3=0 bash "$ST" next --base main) || exit 42
  [ "$(printf '%s\n' "$nx_leg_p3" | kv PURPOSE)" != "converged" ] || exit 43
  [ "$(printf '%s\n' "$nx_leg_p3" | kv PURPOSE)" = "confirmation-full" ] || exit 44
  # Release-state lease remains intact across resume
  rs11=$(bash "$ST" release-state get) || exit 34
  [ "$(printf '%s\n' "$rs11" | kv REBASED_IN_8_0)" = "1" ] || exit 35
  [ "$(printf '%s\n' "$rs11" | kv PINNED_REMOTE_HEAD_SHA)" = "cafebabe" ] || exit 36
  # Fixing a Step 8.1 defect on top of post-rebase HEAD invalidates convergence!
  printf 'post_rebase_fix\n' >> app.txt && git commit -qam "fix: step8 post-rebase fix"
  nx_pr_fix=$(CR_LOOP_MAX_CYCLES=0 bash "$ST" next --base main) || exit 37
  [ "$(printf '%s\n' "$nx_pr_fix" | kv PURPOSE)" != "converged" ] || exit 38
  # Spoof guard: a single clean initial-full round after a Step 8 fix MUST NOT pass mark-converged --post-rebase!
  CR_LOOP_MAX_CYCLES=0 run_r11 initial-full full "$F_CLEAN11" >/dev/null || exit 67
  if bash "$ST" mark-converged --post-rebase --base main >/dev/null 2>&1; then exit 68; fi

  # 11d. Range-scoped diff-check inside verify-final-gate catches committed trailing whitespace on a clean tree
  # EVEN from a subdirectory with diff.relative=true, and NEVER refreshes .git/index!
  git checkout -q -b feat/trailing-ws main
  mkdir -p sub && printf 'ok\n' > sub/ok.txt
  printf 'bad_trailing_ws   \n' >> app.txt && git add sub/ok.txt app.txt && git commit -qam "feat: committed trailing whitespace"
  bash "$ST" init >/dev/null || exit 59
  run_r11 initial-full full "$F_CLEAN11" >/dev/null || exit 60
  run_r11 confirmation-full full "$F_CLEAN11" >/dev/null || exit 61
  bash "$ST" mark-converged --base main >/dev/null || exit 62
  git config diff.relative true
  vfg_ws=$( (cd sub && bash "$ST" verify-final-gate --base main 2>&1) ); rc_ws=$?
  git config --unset diff.relative
  [ "$rc_ws" -eq 1 ] || exit 63
  [ "$(printf '%s\n' "$vfg_ws" | kv DIFF_CHECK)" = "failed" ] || exit 64
  # .git/index mtime/content must not be rewritten by read-only verify-final-gate even after touching a file!
  git checkout -q -b feat/no-index-refresh main
  printf 'clean_line\n' >> app.txt && git commit -qam "feat: clean"
  bash "$ST" init >/dev/null || exit 69
  run_r11 initial-full full "$F_CLEAN11" >/dev/null || exit 70
  run_r11 confirmation-full full "$F_CLEAN11" >/dev/null || exit 71
  bash "$ST" mark-converged --base main >/dev/null || exit 72
  idx_before=$(perl -MDigest::SHA=sha256_hex -e 'open my $f,"<:raw",$ARGV[0]; local $/; print sha256_hex(<$f>)' .git/index)
  touch -t 202601010000 app.txt
  bash "$ST" verify-final-gate --base main >/dev/null || exit 73
  idx_after=$(perl -MDigest::SHA=sha256_hex -e 'open my $f,"<:raw",$ARGV[0]; local $/; print sha256_hex(<$f>)' .git/index)
  [ "$idx_before" = "$idx_after" ] || exit 74

  # 11e. Pure read-only verify-final-gate on uninitialized branch creates ZERO state or lock files!
  git checkout -q -b feat/vfg-uninit main
  sdir_u="$(git rev-parse --git-common-dir)/t3-cr-loop/feat__vfg-uninit"
  if bash "$ST" verify-final-gate --base main >/dev/null 2>&1; then exit 65; fi
  [ ! -e "$sdir_u" ] && [ ! -e "$sdir_u.lock" ] || exit 66
)
expect "section 11a-11e Step 8 verify-final-gate, closed-loop invalidation, post-rebase resume & range-scoped diff-check" "0" "$?"

# --- 12. v1.4.0 Pragmatic P1 ceiling, class-scope policy boundary, late-round P1 downgrade appeal & PR risk tiers ---
(
  export T3_CR_LOOP_CONFIG="$TMP/u12-default.json"
  R12="$TMP/repo12"
  mkdir -p "$R12"
  cd "$R12" || exit 1
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Tester
  printf 'v0\n' > app.txt
  git add app.txt && git commit -qm base
  git checkout -q -b feat/v140-tier-and-appeal
  printf 'v1\n' >> app.txt && git commit -qam feat_v1

  F_P0_P1="$TMP/v140-p0p1.json"
  F_P1_ONE="$TMP/v140-p1-one.json"
  F_P1_TWO_P2="$TMP/v140-p1-two-p2.json"
  F_P2_ONLY="$TMP/v140-p2-only.json"
  cat > "$F_P0_P1" <<'JSON'
{"summary":"p0 and p1","verdict":"findings","findings":[{"severity":"P0","reopens":"","title":"Data loss","location":"app.txt:1","pattern":"p0","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"},{"severity":"P1","reopens":"","title":"Copy nit","location":"app.txt:2","pattern":"p1","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P1_ONE" <<'JSON'
{"summary":"single p1","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Over-graded race","location":"app.txt:1","pattern":"narrow race","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P1_TWO_P2" <<'JSON'
{"summary":"two p1 plus one p2","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Over-graded copy","location":"app.txt:1","pattern":"copy","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"},{"severity":"P1","reopens":"","title":"Over-graded race","location":"app.txt:2","pattern":"race","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"},{"severity":"P2","reopens":"","title":"Minor edge","location":"app.txt:3","pattern":"edge","still_wrong":"","instances":["app.txt:3"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F_P2_ONLY" <<'JSON'
{"summary":"single p2","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Sub-rule combo","location":"app.txt:2","pattern":"422 zero-write","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON

  run_r12() {
    _p="$1"; _m="$2"; _f="$3"; _tag="$4"; _s="${5:-}"
    _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main ${_s:+--since "$_s"} --slots s1 --owner "$OWNER") || return 1
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 1
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t12-$_tag" --child-thread-id "ct12-$_tag" >/dev/null || return 1
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t12-$_tag" --input "$_f" >/dev/null || return 1
    bash "$ST" finish "$_rd" --merged "$_f"
  }

  # 12a. Prompt calibration (project-agnostic positive P0/P1 dual-bar + default-downgrade & policy-boundary no-reopen) & default high-risk tier
  in_def=$(bash "$ST" init) || exit 10
  [ "$(printf '%s\n' "$in_def" | kv CR_LOOP_TIER)" = "high-risk" ] || exit 11
  [ "$(printf '%s\n' "$in_def" | kv ROUND_CAP)" = "3" ] || exit 12
  [ "$(printf '%s\n' "$in_def" | kv MAX_ROUNDS)" = "8" ] || exit 13
  [ "$(printf '%s\n' "$in_def" | kv RISK_PROMPT_ROUND)" = "2" ] || exit 14
  [ "$(printf '%s\n' "$in_def" | kv MAX_CYCLES)" = "2" ] || exit 141
  po12=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER") || exit 15
  rd12=$(printf '%s\n' "$po12" | kv ROUND_DIR)
  grep -q "if a finding fails ANY requirement of a level, downgrade it" "$rd12/prompt.md" || exit 16
  grep -q "MUST satisfy BOTH" "$rd12/prompt.md" || exit 17
  grep -q "fail-closed/zero-wrong-write edge cases recoverable by retry" "$rd12/prompt.md" || exit 18
  grep -qx "Review tier: high-risk" "$rd12/prompt.md" || exit 180
  grep -q "The only exception, for P2: a real, unverified core business or data-safety behavior" "$rd12/prompt.md" || exit 181
  if grep -q "narrow-env test-only assumptions" "$rd12/prompt.md"; then exit 182; fi
  if grep -qE "UNUserNotificationCenter|What's New|UTC-11" "$rd12/prompt.md"; then exit 19; fi
  grep -q "policy-boundary" "$rd12/prompt.md" || exit 20
  bash "$ST" cancel-round "$rd12" --owner "$OWNER" >/dev/null || exit 21

  # 12b. accept-risk --scope-boundary persistence, empty rejection & replay validation
  out_sb1=$(run_r12 initial-full full "$F_P2_ONLY" sb1) || exit 22
  rfp_sb=$(printf '%s\n' "$out_sb1" | kv RISK_FP)
  if bash "$ST" accept-risk "$rfp_sb" --all --base main --scope-boundary "   " --reason "ok" >/dev/null 2>&1; then exit 23; fi
  ar_sb=$(bash "$ST" accept-risk "$rfp_sb" --all --base main --scope-boundary "completed root with redundant completed:true (422 zero-write)" --reason "user accepted zero-write 422") || exit 24
  [ "$(printf '%s\n' "$ar_sb" | kv NEXT_ACTION)" = "converged" ] || exit 25
  [ "$(printf '%s\n' "$ar_sb" | kv SCOPE_BOUNDARY)" = "completed root with redundant completed:true (422 zero-write)" ] || exit 26
  led12=$(bash "$ST" paths | kv LEDGER)
  grep -q '\[policy-boundary: completed root with redundant completed:true (422 zero-write)\]' "$led12" || exit 27
  # Replay with matching scope-boundary succeeds; mismatched scope-boundary fails closed
  ar_rep=$(bash "$ST" accept-risk "$rfp_sb" --all --base main --scope-boundary "completed root with redundant completed:true (422 zero-write)" --reason "user accepted zero-write 422") || exit 28
  [ "$(printf '%s\n' "$ar_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 29
  [ "$(printf '%s\n' "$ar_rep" | kv SCOPE_BOUNDARY)" = "completed root with redundant completed:true (422 zero-write)" ] || exit 30
  if bash "$ST" accept-risk "$rfp_sb" --all --base main --scope-boundary "different boundary" --reason "ok" >/dev/null 2>&1; then exit 31; fi

  # 12c. Late-round P1 downgrade appeal (gated on rounds_in_cycle >= 3 and P0 == 0)
  git checkout -q -b feat/v140-p1-appeal main
  printf 'a1\n' >> app.txt && git commit -qam a1
  bash "$ST" init >/dev/null || exit 32
  # Round 1 (ric=1): P1 appeal NOT eligible
  out_r1=$(run_r12 initial-full full "$F_P1_ONE" r1) || exit 33
  [ "$(printf '%s\n' "$out_r1" | kv P1_APPEAL_ELIGIBLE)" = "0" ] || exit 34
  # Round 2 (ric=2): P1 appeal still NOT eligible
  h_r1=$(git rev-parse HEAD)
  printf 'a2\n' >> app.txt && git commit -qam a2
  out_r2=$(run_r12 incremental incremental "$F_P1_ONE" r2 "$h_r1") || exit 35
  [ "$(printf '%s\n' "$out_r2" | kv P1_APPEAL_ELIGIBLE)" = "0" ] || exit 36
  # Round 3 (ric=3) with P0 > 0: P1 appeal MUST NOT be eligible!
  printf 'a3\n' >> app.txt && git commit -qam a3
  out_r3_p0=$(run_r12 full full "$F_P0_P1" r3p0) || exit 37
  [ "$(printf '%s\n' "$out_r3_p0" | kv P1_APPEAL_ELIGIBLE)" = "0" ] || exit 38
  # Round 4 (ric=4) with P0 == 0, 2 P1s + 1 P2: eligible!
  printf 'a4\n' >> app.txt && git commit -qam a4
  out_r4=$(run_r12 full full "$F_P1_TWO_P2" r4) || exit 39
  [ "$(printf '%s\n' "$out_r4" | kv P1_APPEAL_ELIGIBLE)" = "1" ] || exit 40
  p1_cls=$(printf '%s\n' "$out_r4" | kv P1_APPEAL_CLASSES)
  p1_fp=$(printf '%s\n' "$out_r4" | kv P1_APPEAL_FP)
  [ -n "$p1_cls" ] && [ -n "$p1_fp" ] || exit 41
  first_p1=$(printf '%s' "$p1_cls" | cut -d, -f1)
  second_p1=$(printf '%s' "$p1_cls" | cut -d, -f2)
  # Read-only diagnose surfaces P1_APPEAL_ELIGIBLE=1 & p1-downgrade-appeal-4r exit
  dg12=$(bash "$ST" diagnose --base main) || exit 42
  [ "$(printf '%s\n' "$dg12" | kv P1_APPEAL_ELIGIBLE)" = "1" ] || exit 43
  [ "$(printf '%s\n' "$dg12" | kv P1_APPEAL_FP)" = "$p1_fp" ] || exit 44
  printf '%s\n' "$dg12" | kv RECOMMENDED_EXITS | grep -q 'p1-downgrade-appeal-4r' || exit 45
  # Fail-closed checks: empty reason, wrong FP, dirty tree
  if bash "$ST" downgrade-p1 "$p1_fp" --all --base main --reason "   " >/dev/null 2>&1; then exit 46; fi
  if bash "$ST" downgrade-p1 "0000000000000000" --all --base main --reason "ok" >/dev/null 2>&1; then exit 47; fi
  printf 'dirty\n' >> app.txt
  if bash "$ST" downgrade-p1 "$p1_fp" --all --base main --reason "ok" >/dev/null 2>&1; then exit 48; fi
  git checkout -- app.txt
  # Partial downgrade first_p1 -> remaining second_p1 + replay
  dp1=$(bash "$ST" downgrade-p1 "$p1_fp" --classes "$first_p1" --base main --reason "user confirmed display copy only") || exit 49
  [ "$(printf '%s\n' "$dp1" | kv DOWNGRADED_P1)" = "$first_p1" ] || exit 50
  [ "$(printf '%s\n' "$dp1" | kv REMAINING_P1_CLASSES)" = "$second_p1" ] || exit 51
  [ "$(printf '%s\n' "$dp1" | kv RISK_ACCEPTABLE)" = "0" ] || exit 52
  next_p1_fp=$(printf '%s\n' "$dp1" | kv NEXT_P1_APPEAL_FP)
  [ -n "$next_p1_fp" ] || exit 53
  dp1_rep=$(bash "$ST" downgrade-p1 "$p1_fp" --classes "$first_p1" --base main --reason "user confirmed display copy only") || exit 54
  [ "$(printf '%s\n' "$dp1_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 55
  [ "$(printf '%s\n' "$dp1_rep" | kv NEXT_P1_APPEAL_FP)" = "$next_p1_fp" ] || exit 56
  # Downgrade remaining second_p1 -> transitions cleanly to RISK_ACCEPTABLE=1 with all 3 classes (2 downgraded P1s + 1 original P2)!
  dp2=$(bash "$ST" downgrade-p1 "$next_p1_fp" --classes "$second_p1" --base main --reason "user confirmed zero-write narrow race") || exit 57
  [ "$(printf '%s\n' "$dp2" | kv RISK_ACCEPTABLE)" = "1" ] || exit 58
  [ "$(printf '%s\n' "$dp2" | kv NEXT_ACTION)" = "accept-risk-4r" ] || exit 59
  rfp_after=$(printf '%s\n' "$dp2" | kv RISK_FP)
  rcls_after=$(printf '%s\n' "$dp2" | kv RISK_CLASSES)
  [ -n "$rfp_after" ] && [ "$(printf '%s\n' "$rcls_after" | tr ',' '\n' | wc -l | tr -d ' ')" = "3" ] || exit 60
  # Replay of final downgrade returns exact same RISK_FP
  dp2_rep=$(bash "$ST" downgrade-p1 "$next_p1_fp" --classes "$second_p1" --base main --reason "user confirmed zero-write narrow race") || exit 61
  [ "$(printf '%s\n' "$dp2_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 62
  [ "$(printf '%s\n' "$dp2_rep" | kv RISK_FP)" = "$rfp_after" ] || exit 63
  # Now accept-risk converges cleanly on the full round and mark-converged succeeds!
  ar_after=$(bash "$ST" accept-risk "$rfp_after" --all --base main --scope-boundary "display copy + zero-write 422 race" --reason "user confirmed all downgraded P2s") || exit 64
  [ "$(printf '%s\n' "$ar_after" | kv NEXT_ACTION)" = "converged" ] || exit 65
  bash "$ST" mark-converged --base main >/dev/null || exit 66
  bash "$ST" verify-final-gate --base main >/dev/null || exit 67

  # 12d. PR risk-tier preset ui-light (init --tier ui-light, early RISK_PROMPT_MANDATORY at round 2, env override, config knobs.tier)
  git checkout -q -b feat/v140-ui-light main
  printf 'u1\n' >> app.txt && git commit -qam u1
  in_ui=$(bash "$ST" init --tier ui-light) || exit 68
  [ "$(printf '%s\n' "$in_ui" | kv CR_LOOP_TIER)" = "ui-light" ] || exit 69
  [ "$(printf '%s\n' "$in_ui" | kv ROUND_CAP)" = "2" ] || exit 70
  [ "$(printf '%s\n' "$in_ui" | kv MAX_ROUNDS)" = "4" ] || exit 71
  [ "$(printf '%s\n' "$in_ui" | kv RISK_PROMPT_ROUND)" = "2" ] || exit 72
  # Explicit CR_LOOP_ROUND_CAP overrides ui-light preset while MAX_ROUNDS stays 4
  in_ui_ov=$(CR_LOOP_ROUND_CAP=3 bash "$ST" init) || exit 73
  [ "$(printf '%s\n' "$in_ui_ov" | kv ROUND_CAP)" = "3" ] || exit 74
  [ "$(printf '%s\n' "$in_ui_ov" | kv MAX_ROUNDS)" = "4" ] || exit 75
  # Round 1 dirty P2 -> RISK_PROMPT_MANDATORY=0; Round 2 dirty P2 -> RISK_PROMPT_MANDATORY=1 (early 4r aggregation!)
  u_r1=$(run_r12 initial-full full "$F_P2_ONLY" u1) || exit 76
  [ "$(printf '%s\n' "$u_r1" | kv RISK_PROMPT_MANDATORY)" = "0" ] || exit 77
  h_u1=$(git rev-parse HEAD)
  printf 'u2\n' >> app.txt && git commit -qam u2
  u_r2=$(run_r12 incremental incremental "$F_P2_ONLY" u2 "$h_u1") || exit 78
  [ "$(printf '%s\n' "$u_r2" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 79
  # Config knobs.tier validation
  CFG12_OK="$TMP/cfg12-ok.json"
  CFG12_BAD="$TMP/cfg12-bad.json"
  cat > "$CFG12_OK" <<'JSON'
{"version":1,"authorizedProviders":["codex"],"defaultReviewer":{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"medium"},"council":{"effortMode":"per-model","reviewers":[{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"high"}]},"knobs":{"tier":"ui-light"}}
JSON
  cat > "$CFG12_BAD" <<'JSON'
{"version":1,"authorizedProviders":["codex"],"defaultReviewer":{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"medium"},"council":{"effortMode":"per-model","reviewers":[{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"high"}]},"knobs":{"tier":"bogus"}}
JSON
  T3_CR_LOOP_CONFIG="$TMP/u12.json" bash "$ST" config-set --file "$CFG12_OK" >/dev/null || exit 80
  if T3_CR_LOOP_CONFIG="$TMP/u12-bad.json" bash "$ST" config-set --file "$CFG12_BAD" >/dev/null 2>&1; then exit 81; fi
  git checkout -q -b feat/v140-cfg-tier main
  in_cfg_ui=$(T3_CR_LOOP_CONFIG="$TMP/u12.json" bash "$ST" init) || exit 82
  [ "$(printf '%s\n' "$in_cfg_ui" | kv CR_LOOP_TIER)" = "ui-light" ] || exit 83
  [ "$(printf '%s\n' "$in_cfg_ui" | kv ROUND_CAP)" = "2" ] || exit 84
  [ "$(printf '%s\n' "$in_cfg_ui" | kv MAX_ROUNDS)" = "4" ] || exit 85
  [ "$(printf '%s\n' "$in_cfg_ui" | kv RISK_PROMPT_ROUND)" = "2" ] || exit 86
)
expect "section 12 v1.4.0 positive P0/P1 dual-bar rubric, --scope-boundary policy exemption, late-round downgrade-p1 -> 4r, and CR_LOOP_TIER ui-light presets" "0" "$?"

PLUGIN_DIR=$(cd "$HERE/.." && pwd -P)
for f in \
  "$PLUGIN_DIR/references/review-protocol.md" \
  "$PLUGIN_DIR/skills/t3-cr-loop/SKILL.md" \
  "$PLUGIN_DIR/skills/t3-cr-loop-merge/SKILL.md" \
  "$PLUGIN_DIR/skills/t3-cr-loop-pr/SKILL.md"
do
  grep -q "Final Full Verification Gate" "$f" && grep -q "verify-final-gate" "$f" && grep -q "final-verification-failed" "$f" && ok || bad "missing Step 8 verify-final-gate / Final Full Verification Gate / final-verification-failed in $f"
done
for ref in \
  "$PLUGIN_DIR/references/edge-cases.md" \
  "$PLUGIN_DIR/references/pr-fallback-and-recovery.md"
do
  [ -f "$ref" ] && ok || bad "missing cold-path reference file $ref"
done

CR_DISP="$HERE/t3-delegate-dispatch.sh"
out_cr_d=$(bash "$CR_DISP" --provider codex --model gpt-6.2-sol --options-json '{"reasoningEffort":"medium"}' --role review --isolation shared --mode async --client-request-id cr-1 --task "review diff" --dry-run)
expect "t3-cr-loop t3-delegate-dispatch --dry-run succeeds" "0" "$?"
perl -MJSON::PP -e 'my $j = JSON::PP->new->utf8->decode($ARGV[0]); die if exists $j->{runtimeMode}; die unless $j->{role} eq "review" && $j->{target}{options}{reasoningEffort} eq "medium";' -- "$out_cr_d"
expect "t3-cr-loop dispatch payload omits runtimeMode" "0" "$?"
bash "$CR_DISP" --provider codex --model gpt-6.2-sol --role review --task "x" --runtime-mode approval-required --dry-run >/dev/null 2>&1
expect "t3-cr-loop dispatch rejects approval-required" "2" "$?"
bash "$CR_DISP" --provider codex --model gpt-6.2-sol --role reviewer --task "x" --dry-run >/dev/null 2>&1
expect "t3-cr-loop dispatch rejects role=reviewer" "2" "$?"

# Section 13: v1.4.2 accept-risk --autonomous-session audit marker, replay parity, and human-only red-lines
AUTO_CR_REPO="$TMP/auto-cr-repo"
mkdir -p "$AUTO_CR_REPO"
(
  cd "$AUTO_CR_REPO" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name t
  printf 'a\n' > app.txt && git add app.txt && git commit -qm base
  git switch -qc feat/auto-4r
  printf 'b\n' >> app.txt && git commit -qam feat1
  bash "$ST" init >/dev/null || exit 10

  F_P2_A="$TMP/p2-auto.json"
  cat > "$F_P2_A" <<'EOF'
{"summary":"One low-ROI P2 edge case.","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Tiny edge formatting","location":"app.txt:2","pattern":"edge","still_wrong":"","instances":["app.txt:2"],"fix":"trim","prevent":"none"}],"step_back":[],"out_of_scope":[]}
EOF
  po_a=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER") || exit 11
  RDA=$(printf '%s\n' "$po_a" | kv ROUND_DIR)
  bash "$ST" claim-slot "$RDA" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 12
  bash "$ST" record-dispatch "$RDA" --slot s1 --attempt 1 --owner "$OWNER" --task-id ta1 --child-thread-id cta1 >/dev/null || exit 13
  bash "$ST" record-result "$RDA" --slot s1 --attempt 1 --owner "$OWNER" --task-id ta1 --input "$F_P2_A" >/dev/null || exit 14
  fin_a=$(bash "$ST" finish "$RDA") || exit 15
  RFP_A=$(printf '%s\n' "$fin_a" | kv RISK_FP)
  [ -n "$RFP_A" ] || exit 16

  # Malformed --autonomous-session fails closed (path traversal / whitespace / short)
  if bash "$ST" accept-risk "$RFP_A" --all --base main --autonomous-session "../evil" --reason "bad" >/dev/null 2>&1; then exit 17; fi
  if bash "$ST" accept-risk "$RFP_A" --all --base main --autonomous-session "ab" --reason "bad" >/dev/null 2>&1; then exit 18; fi

  # Valid --autonomous-session succeeds, prints AUTONOMOUS_SESSION=, records audit marker in ledger
  ar_out=$(bash "$ST" accept-risk "$RFP_A" --all --base main --autonomous-session "auto-20261206T120000Z-deadbeef" --reason "low-ROI P2 edge case") || exit 19
  [ "$(printf '%s\n' "$ar_out" | kv AUTONOMOUS_SESSION)" = "auto-20261206T120000Z-deadbeef" ] || exit 20
  [ "$(printf '%s\n' "$ar_out" | kv NEXT_ACTION)" = "converged" ] || exit 21
  LEDGER_A=$(bash "$ST" paths | kv LEDGER)
  grep -q 'autonomous-mode session auto-20261206T120000Z-deadbeef' "$LEDGER_A" || exit 22

  # Idempotent replay matches identical --autonomous-session and rejects mismatched or omitted one
  rep_ok=$(bash "$ST" accept-risk "$RFP_A" --all --base main --autonomous-session "auto-20261206T120000Z-deadbeef" --reason "low-ROI P2 edge case") || exit 23
  [ "$(printf '%s\n' "$rep_ok" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 24
  [ "$(printf '%s\n' "$rep_ok" | kv AUTONOMOUS_SESSION)" = "auto-20261206T120000Z-deadbeef" ] || exit 25
  if bash "$ST" accept-risk "$RFP_A" --all --base main --autonomous-session "auto-20261206T120000Z-other111" --reason "mismatch" >/dev/null 2>&1; then exit 26; fi
  if bash "$ST" accept-risk "$RFP_A" --all --base main --reason "omitted" >/dev/null 2>&1; then exit 27; fi

  # downgrade-p1 and ack-rules reject malformed --autonomous-session tokens fail-closed
  if bash "$ST" downgrade-p1 "0123456789abcdef" --all --base main --autonomous-session "../evil" --reason "forbid" >/dev/null 2>&1; then exit 28; fi
  if bash "$ST" ack-rules "0123456789abcdef" --base main --autonomous-session "ab" >/dev/null 2>&1; then exit 29; fi

  # v1.4.4: ack-rules accepts valid --autonomous-session and records audit note in ledger
  git switch -qc feat/auto-rules main
  printf 'rule-line-1\nrule-line-2\n' > AGENTS.md
  git add AGENTS.md && git commit -qm add-rules
  git switch -qc feat/auto-rules-mod
  printf 'rule-line-1-rewritten\n' > AGENTS.md
  git commit -qam rewrite-rules
  bash "$ST" init >/dev/null || exit 30
  F_CLEAN_R="$TMP/clean-rules-auto.json"
  cat > "$F_CLEAN_R" <<'EOF'
{"summary":"Clean code.","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}
EOF
  po_r=$(bash "$ST" prepare --purpose initial-full --mode full --base feat/auto-rules --slots s1 --owner "$OWNER") || exit 31
  RDR=$(printf '%s\n' "$po_r" | kv ROUND_DIR)
  bash "$ST" claim-slot "$RDR" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 32
  bash "$ST" record-dispatch "$RDR" --slot s1 --attempt 1 --owner "$OWNER" --task-id tr1 --child-thread-id ctr1 >/dev/null || exit 33
  bash "$ST" record-result "$RDR" --slot s1 --attempt 1 --owner "$OWNER" --task-id tr1 --input "$F_CLEAN_R" >/dev/null || exit 34
  fin_r=$(bash "$ST" finish "$RDR") || exit 35
  RULES_FP_A=$(printf '%s\n' "$fin_r" | kv RULES_FP)
  [ -n "$RULES_FP_A" ] || exit 36
  ack_out=$(bash "$ST" ack-rules "$RULES_FP_A" --base feat/auto-rules --autonomous-session "auto-20261207T010000Z-aaaa1111" "recommended rule update") || exit 37
  [ "$(printf '%s\n' "$ack_out" | kv AUTONOMOUS_SESSION)" = "auto-20261207T010000Z-aaaa1111" ] || exit 38
  LEDGER_R=$(bash "$ST" paths | kv LEDGER)
  grep -q 'autonomous-mode session auto-20261207T010000Z-aaaa1111' "$LEDGER_R" || exit 39

  # v1.4.4: downgrade-p1 accepts valid --autonomous-session with audit note & replay parity (rounds_in_cycle >= 3)
  git switch -qc feat/auto-p1 main
  printf 'x\n' >> app.txt && git commit -qam p1-c1
  bash "$ST" init >/dev/null || exit 40
  F_P1_A="$TMP/p1-auto.json"
  cat > "$F_P1_A" <<'EOF'
{"summary":"One late P1.","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Over-graded copy issue","location":"app.txt:2","pattern":"copy","still_wrong":"","instances":["app.txt:2"],"fix":"tweak","prevent":"none"}],"step_back":[],"out_of_scope":[]}
EOF
  for rn in 1 2 3; do
    po_p=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER") || exit 41
    RDP=$(printf '%s\n' "$po_p" | kv ROUND_DIR)
    bash "$ST" claim-slot "$RDP" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 42
    bash "$ST" record-dispatch "$RDP" --slot s1 --attempt 1 --owner "$OWNER" --task-id "tp$rn" --child-thread-id "ctp$rn" >/dev/null || exit 43
    bash "$ST" record-result "$RDP" --slot s1 --attempt 1 --owner "$OWNER" --task-id "tp$rn" --input "$F_P1_A" >/dev/null || exit 44
    fin_p=$(bash "$ST" finish "$RDP") || exit 45
    if [ "$rn" -lt 3 ]; then
      printf 'y%s\n' "$rn" >> app.txt && git commit -qam "p1-c$rn"
    fi
  done
  P1_FP_A=$(printf '%s\n' "$fin_p" | kv P1_APPEAL_FP)
  [ -n "$P1_FP_A" ] || exit 46
  dp_out=$(bash "$ST" downgrade-p1 "$P1_FP_A" --all --base main --autonomous-session "auto-20261207T010000Z-bbbb2222" --reason "over-graded copy issue") || exit 47
  [ "$(printf '%s\n' "$dp_out" | kv AUTONOMOUS_SESSION)" = "auto-20261207T010000Z-bbbb2222" ] || exit 48
  [ "$(printf '%s\n' "$dp_out" | kv NEXT_ACTION)" = "accept-risk-4r" ] || exit 49
  LEDGER_P=$(bash "$ST" paths | kv LEDGER)
  grep -q 'autonomous-mode session auto-20261207T010000Z-bbbb2222' "$LEDGER_P" || exit 50
  dp_rep=$(bash "$ST" downgrade-p1 "$P1_FP_A" --all --base main --autonomous-session "auto-20261207T010000Z-bbbb2222" --reason "over-graded copy issue") || exit 51
  [ "$(printf '%s\n' "$dp_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 52
  if bash "$ST" downgrade-p1 "$P1_FP_A" --all --base main --autonomous-session "auto-20261207T010000Z-other333" --reason "mismatch" >/dev/null 2>&1; then exit 53; fi
)
expect "section 13 v1.4.4 accept-risk/ack-rules/downgrade-p1 --autonomous-session audit & replay parity" "0" "$?"

# Section 14: Review boundary injection (scope-brief), anti-over-engineering red line & DIFF_BLOAT_WARNING,
# any-round user-adjudicated dispute gate (adjudicate-scope), and standard review tier
(
  export T3_CR_LOOP_CONFIG="$TMP/u14-default.json"
  R14="$TMP/repo14"
  mkdir -p "$R14"
  cd "$R14" || exit 1
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Tester
  printf 'base_line\n' > app.txt
  git add app.txt && git commit -qm base

  F14_P0_P2="$TMP/s14-p0-p2.json"
  F14_P0_ONLY="$TMP/s14-p0-only.json"
  F14_P2_ONLY="$TMP/s14-p2-only.json"
  F14_P2_REOPEN="$TMP/s14-p2-reopen.json"
  F14_CLEAN="$TMP/s14-clean.json"
  cat > "$F14_P0_P2" <<'JSON'
{"summary":"out-of-scope P0 and minor P2","verdict":"findings","findings":[{"severity":"P0","reopens":"","title":"Adversarial host shell bypass","location":"app.txt:1","pattern":"untrusted local root shell","still_wrong":"","instances":["app.txt:1"],"fix":"sandbox","prevent":"test"},{"severity":"P2","reopens":"","title":"Minor edge formatting","location":"app.txt:2","pattern":"formatting","still_wrong":"","instances":["app.txt:2"],"fix":"trim","prevent":"test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F14_P0_ONLY" <<'JSON'
{"summary":"single out-of-scope P0","verdict":"findings","findings":[{"severity":"P0","reopens":"","title":"Speculative local sandbox escape","location":"app.txt:1","pattern":"local shell","still_wrong":"","instances":["app.txt:1"],"fix":"sandbox","prevent":"test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F14_P2_ONLY" <<'JSON'
{"summary":"single p2","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Minor edge","location":"app.txt:2","pattern":"edge","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F14_P2_REOPEN" <<'JSON'
{"summary":"reopen C1","verdict":"findings","findings":[{"severity":"P2","reopens":"C1","title":"Minor edge","location":"app.txt:2","pattern":"edge","still_wrong":"still open","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F14_CLEAN" <<'JSON'
{"summary":"clean","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}
JSON

  run_r14() {
    _p="$1"; _m="$2"; _f="$3"; _tag="$4"; _s="${5:-}"
    _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main ${_s:+--since "$_s"} --slots s1 --owner "$OWNER") || return 1
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 1
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t14-$_tag" --child-thread-id "ct14-$_tag" >/dev/null || return 1
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t14-$_tag" --input "$_f" >/dev/null || return 1
    bash "$ST" finish "$_rd" --merged "$_f"
  }

  # 14a. standard tier preset (init --tier standard, early RISK_PROMPT_MANDATORY at round 2, config-set + config-show)
  git checkout -q -b feat/s14-standard main
  printf 'std1\n' >> app.txt && git commit -qam std1
  in_std=$(bash "$ST" init --tier standard) || exit 10
  [ "$(printf '%s\n' "$in_std" | kv CR_LOOP_TIER)" = "standard" ] || exit 11
  [ "$(printf '%s\n' "$in_std" | kv ROUND_CAP)" = "2" ] || exit 12
  [ "$(printf '%s\n' "$in_std" | kv MAX_ROUNDS)" = "6" ] || exit 13
  [ "$(printf '%s\n' "$in_std" | kv RISK_PROMPT_ROUND)" = "2" ] || exit 14
  s_r1=$(run_r14 initial-full full "$F14_P2_ONLY" std1) || exit 15
  [ "$(printf '%s\n' "$s_r1" | kv RISK_PROMPT_MANDATORY)" = "0" ] || exit 16
  h_s1=$(git rev-parse HEAD)
  printf 'std2\n' >> app.txt && git commit -qam std2
  s_r2=$(run_r14 incremental incremental "$F14_P2_ONLY" std2 "$h_s1") || exit 17
  [ "$(printf '%s\n' "$s_r2" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 18

  CFG14_STD="$TMP/cfg14-std.json"
  cat > "$CFG14_STD" <<'JSON'
{"version":1,"authorizedProviders":["codex"],"defaultReviewer":{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"medium"},"council":{"effortMode":"per-model","reviewers":[{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"high"}]},"knobs":{"tier":"standard"}}
JSON
  T3_CR_LOOP_CONFIG="$TMP/u14-std.json" bash "$ST" config-set --file "$CFG14_STD" >/dev/null || exit 19
  cs14=$(T3_CR_LOOP_CONFIG="$TMP/u14-std.json" bash "$ST" config-show) || exit 20
  [ "$(printf '%s\n' "$cs14" | kv CONFIG_VALID)" = "1" ] || exit 21
  [ "$(printf '%s\n' "$cs14" | kv KNOB_tier)" = "standard" ] || exit 22
  git checkout -q -b feat/s14-cfg-std main
  in_cfg_std=$(T3_CR_LOOP_CONFIG="$TMP/u14-std.json" bash "$ST" init) || exit 23
  [ "$(printf '%s\n' "$in_cfg_std" | kv CR_LOOP_TIER)" = "standard" ] || exit 24
  [ "$(printf '%s\n' "$in_cfg_std" | kv MAX_ROUNDS)" = "6" ] || exit 25

  # 14b. Review boundary injection (--scope-brief, --scope-brief-file, set-scope-brief) & proportionality red line
  git checkout -q -b feat/s14-scope-brief main
  printf 'sb1\n' >> app.txt && git commit -qam sb1
  in_sb=$(bash "$ST" init --scope-brief "Scope: UI settings only. Non-Goals: multi-tenant OS sandbox hardening.") || exit 26
  [ "$(printf '%s\n' "$in_sb" | kv SCOPE_BRIEF_SET)" = "1" ] || exit 27
  po_sb=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER") || exit 28
  rd_sb=$(printf '%s\n' "$po_sb" | kv ROUND_DIR)
  grep -q "REVIEW BOUNDARY & NON-GOALS (AUTHORITATIVE SCOPE)" "$rd_sb/prompt.md" || exit 29
  grep -q "Non-Goals: multi-tenant OS sandbox hardening." "$rd_sb/prompt.md" || exit 30
  grep -q "MUST go in out_of_scope\[\]" "$rd_sb/prompt.md" || exit 31
  grep -q "Proportionality & anti-over-engineering" "$rd_sb/prompt.md" || exit 32
  # Verify t3-cr-context.pl card + read stays 100% compatible with scope-brief injected prompts
  c_sb=$(bash "$ST" claim-slot "$rd_sb" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}') || exit 33
  crid_sb=$(printf '%s\n' "$c_sb" | kv CLIENT_REQUEST_ID)
  card_sb=$(perl "$HERE/t3-cr-context.pl" card "$rd_sb" "$OWNER" "$crid_sb") || exit 34
  printf '%s\n' "$card_sb" | grep -q 't3-cr-context.pl' || exit 35
  bash "$ST" cancel-round "$rd_sb" --owner "$OWNER" >/dev/null || exit 36
  # set-scope-brief --file, --clear, and symlink / empty rejections
  SB_FILE="$TMP/s14-brief.md"
  printf 'Threat model: trusted local developer workstation.\n' > "$SB_FILE"
  ln -s "$SB_FILE" "$TMP/s14-brief-link.md"
  if bash "$ST" set-scope-brief --file "$TMP/s14-brief-link.md" >/dev/null 2>&1; then exit 37; fi
  if bash "$ST" set-scope-brief --text "   " >/dev/null 2>&1; then exit 38; fi
  ssb_f=$(bash "$ST" set-scope-brief --file "$SB_FILE") || exit 39
  [ "$(printf '%s\n' "$ssb_f" | kv SCOPE_BRIEF_SET)" = "1" ] || exit 40
  po_sb2=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER") || exit 41
  rd_sb2=$(printf '%s\n' "$po_sb2" | kv ROUND_DIR)
  grep -q "Threat model: trusted local developer workstation." "$rd_sb2/prompt.md" || exit 42
  bash "$ST" cancel-round "$rd_sb2" --owner "$OWNER" >/dev/null || exit 43
  ssb_clr=$(bash "$ST" set-scope-brief --clear) || exit 44
  [ "$(printf '%s\n' "$ssb_clr" | kv SCOPE_BRIEF_SET)" = "0" ] || exit 45

  # 14c. Advisory DIFF_BLOAT_WARNING (Round 1 baseline -> Round 2 small fix=0 -> Round 3 bloated +250 lines=1)
  git checkout -q -b feat/s14-bloat main
  perl -e 'print "base_feat_line_$_\n" for 1..50' > bloat.txt
  git add bloat.txt && git commit -qm "feat: 50-line baseline"
  bash "$ST" init >/dev/null || exit 46
  b_r1=$(run_r14 initial-full full "$F14_P2_ONLY" b1) || exit 47
  [ "$(printf '%s\n' "$b_r1" | kv BASELINE_DIFF_LINES)" = "50" ] || exit 48
  [ "$(printf '%s\n' "$b_r1" | kv CURRENT_DIFF_LINES)" = "50" ] || exit 49
  [ "$(printf '%s\n' "$b_r1" | kv DIFF_BLOAT_WARNING)" = "0" ] || exit 50
  h_b1=$(git rev-parse HEAD)
  perl -e 'print "small_fix_$_\n" for 1..10' >> bloat.txt
  git commit -qam "fix: small 10-line fix"
  b_r2=$(run_r14 incremental incremental "$F14_P2_ONLY" b2 "$h_b1") || exit 51
  [ "$(printf '%s\n' "$b_r2" | kv BASELINE_DIFF_LINES)" = "50" ] || exit 52
  [ "$(printf '%s\n' "$b_r2" | kv CURRENT_DIFF_LINES)" = "60" ] || exit 53
  [ "$(printf '%s\n' "$b_r2" | kv DIFF_BLOAT_WARNING)" = "0" ] || exit 54
  h_b2=$(git rev-parse HEAD)
  perl -e 'print "defensive_bloat_$_\n" for 1..250' >> bloat.txt
  git commit -qam "fix: over-engineered 250-line defense"
  b_r3=$(run_r14 incremental incremental "$F14_P2_ONLY" b3 "$h_b2") || exit 55
  [ "$(printf '%s\n' "$b_r3" | kv BASELINE_DIFF_LINES)" = "50" ] || exit 56
  [ "$(printf '%s\n' "$b_r3" | kv CURRENT_DIFF_LINES)" = "310" ] || exit 57
  [ "$(printf '%s\n' "$b_r3" | kv DIFF_BLOAT_WARNING)" = "1" ] || exit 58

  # 14d. Any-round user-adjudicated dispute gate (adjudicate-scope --user-confirmed)
  git checkout -q -b feat/s14-adjudicate main
  printf 'adj1\n' >> app.txt && git commit -qam adj1
  bash "$ST" init >/dev/null || exit 59
  # Round 1 single-reviewer P0 + P2 emits DISPUTE_FP and DISPUTE_CLASSES
  a_r1=$(run_r14 initial-full full "$F14_P0_P2" adj1) || exit 60
  dfp1=$(printf '%s\n' "$a_r1" | kv DISPUTE_FP)
  dcls1=$(printf '%s\n' "$a_r1" | kv DISPUTE_CLASSES)
  [ -n "$dfp1" ] && [ "$dcls1" = "C1,C2" ] || exit 61
  # Read-only diagnose surfaces DISPUTE_FP
  dg14=$(bash "$ST" diagnose --base main) || exit 62
  [ "$(printf '%s\n' "$dg14" | kv DISPUTE_FP)" = "$dfp1" ] || exit 63
  # Fail-closed: missing --user-confirmed MUST fail (agent self-approval forbidden!)
  if bash "$ST" adjudicate-scope "$dfp1" --classes C1 --decision out-of-scope --reason "out" --evidence "app.txt:1" --scope-boundary "local CLI" --base main >/dev/null 2>&1; then exit 64; fi
  # Fail-closed: out-of-scope without --scope-boundary MUST fail
  if bash "$ST" adjudicate-scope "$dfp1" --classes C1 --decision out-of-scope --user-confirmed --reason "out" --evidence "app.txt:1" --base main >/dev/null 2>&1; then exit 65; fi
  # Fail-closed: missing --evidence MUST fail
  if bash "$ST" adjudicate-scope "$dfp1" --classes C1 --decision out-of-scope --user-confirmed --reason "out" --scope-boundary "local CLI" --base main >/dev/null 2>&1; then exit 66; fi
  # Fail-closed: wrong DISPUTE_FP or dirty tree MUST fail
  if bash "$ST" adjudicate-scope "0000000000000000" --classes C1 --decision must-fix --user-confirmed --reason "r" --evidence "e" --base main >/dev/null 2>&1; then exit 67; fi
  printf 'dirty\n' >> app.txt
  if bash "$ST" adjudicate-scope "$dfp1" --classes C1 --decision must-fix --user-confirmed --reason "r" --evidence "e" --base main >/dev/null 2>&1; then exit 68; fi
  git checkout -- app.txt
  # Ruling 1: must-fix on C2 records audit note and keeps C1,C2 blocking
  mf_out=$(bash "$ST" adjudicate-scope "$dfp1" --classes C2 --decision must-fix --user-confirmed --reason "user wants formatting fixed" --evidence "app.txt:2 trivial fix" --base main) || exit 69
  [ "$(printf '%s\n' "$mf_out" | kv DECISION)" = "must-fix" ] || exit 70
  [ "$(printf '%s\n' "$mf_out" | kv NEXT_ACTION)" = "fix-must-fix" ] || exit 71
  [ "$(printf '%s\n' "$mf_out" | kv REMAINING_BLOCKING_CLASSES)" = "C1,C2" ] || exit 72
  led14=$(bash "$ST" paths | kv LEDGER)
  sdir14=$(bash "$ST" paths | kv STATE_DIR)
  grep -q "user-confirmed-must-fix.*C2" "$led14" || exit 73
  # Ruling 2: out-of-scope on Round 1 P0 (C1) writes scope-excluded + scope-whitelist.md & opens RISK_ACCEPTABLE=1 for remaining C2
  oos_out=$(bash "$ST" adjudicate-scope "$dfp1" --classes C1 --decision out-of-scope --user-confirmed \
    --reason "local dev guardrail only" --evidence "app.txt:1 not an OS sandbox" \
    --scope-boundary "Local developer CLI — adversarial host shell is outside threat model" --base main) || exit 74
  [ "$(printf '%s\n' "$oos_out" | kv DECISION)" = "out-of-scope" ] || exit 75
  [ "$(printf '%s\n' "$oos_out" | kv SCOPE_WHITELIST_UPDATED)" = "1" ] || exit 76
  [ "$(printf '%s\n' "$oos_out" | kv REMAINING_BLOCKING_CLASSES)" = "C2" ] || exit 77
  [ "$(printf '%s\n' "$oos_out" | kv RISK_ACCEPTABLE)" = "1" ] || exit 78
  [ "$(printf '%s\n' "$oos_out" | kv NEXT_ACTION)" = "fix-remaining" ] || exit 79
  ndfp=$(printf '%s\n' "$oos_out" | kv NEXT_DISPUTE_FP)
  [ -n "$ndfp" ] || exit 80
  grep -q "scope-excluded (confirmed by user" "$led14" || exit 81
  grep -q "Local developer CLI — adversarial host shell is outside threat model" "$sdir14/scope-whitelist.md" || exit 82
  # Verify next prompt automatically injects scope-whitelist.md, and t3-cr-report.pl still works on round 1!
  r1_dir=$(dirname "$(printf '%s\n' "$a_r1" | kv RESULT)")
  perl "$HERE/t3-cr-report.pl" "$OWNER" "$r1_dir" >/dev/null || exit 83
  po_wl=$(bash "$ST" prepare --purpose full --mode full --base main --slots s1 --owner "$OWNER") || exit 84
  rd_wl=$(printf '%s\n' "$po_wl" | kv ROUND_DIR)
  grep -q "User-confirmed out-of-scope boundaries (do not re-report):" "$rd_wl/prompt.md" || exit 85
  grep -q "Local developer CLI — adversarial host shell is outside threat model" "$rd_wl/prompt.md" || exit 86
  bash "$ST" cancel-round "$rd_wl" --owner "$OWNER" >/dev/null || exit 87
  # Ruling 3: downgrade-to-risk on remaining C2 converges the full round cleanly -> mark-converged + verify-final-gate succeed!
  dtr_out=$(bash "$ST" adjudicate-scope "$ndfp" --classes C2 --decision downgrade-to-risk --user-confirmed \
    --reason "user accepted minor formatting edge" --evidence "app.txt:2 cosmetic only" --base main) || exit 88
  [ "$(printf '%s\n' "$dtr_out" | kv DECISION)" = "downgrade-to-risk" ] || exit 89
  [ "$(printf '%s\n' "$dtr_out" | kv CLEAN_STREAK)" = "2" ] || exit 90
  [ "$(printf '%s\n' "$dtr_out" | kv NEXT_ACTION)" = "converged" ] || exit 91
  grep -q "accepted-risk (known risk, confirmed by user via scope/severity adjudication" "$led14" || exit 92
  bash "$ST" mark-converged --base main >/dev/null || exit 93
  bash "$ST" verify-final-gate --base main >/dev/null || exit 94

  # 14e. Incremental round out-of-scope adjudication -> transitions to confirmation-full (clean_streak=1)
  git checkout -q -b feat/s14-inc-adjudicate main
  printf 'inc1\n' >> app.txt && git commit -qam inc1
  bash "$ST" init >/dev/null || exit 95
  run_r14 initial-full full "$F14_P2_ONLY" inc1 >/dev/null || exit 96
  h_inc1=$(git rev-parse HEAD)
  printf 'inc2\n' >> app.txt && git commit -qam inc2
  inc_r2=$(run_r14 incremental incremental "$F14_P0_ONLY" inc2 "$h_inc1") || exit 97
  dfp_inc=$(printf '%s\n' "$inc_r2" | kv DISPUTE_FP)
  cls_inc=$(printf '%s\n' "$inc_r2" | kv DISPUTE_CLASSES)
  inc_adj=$(bash "$ST" adjudicate-scope "$dfp_inc" --classes "$cls_inc" --decision out-of-scope --user-confirmed \
    --reason "out of threat model" --evidence "app.txt:1" --scope-boundary "No local root sandbox" --base main) || exit 98
  [ "$(printf '%s\n' "$inc_adj" | kv CLEAN_STREAK)" = "1" ] || exit 99
  [ "$(printf '%s\n' "$inc_adj" | kv NEXT_ACTION)" = "confirmation-full" ] || exit 100
  nx_inc=$(bash "$ST" next --base main) || exit 101
  [ "$(printf '%s\n' "$nx_inc" | kv PURPOSE)" = "confirmation-full" ] || exit 102

  # 14f. scope-excluded clears per-class reopen breach counter
  git checkout -q -b feat/s14-reopen-clear main
  printf 'rc1\n' >> app.txt && git commit -qam rc1
  bash "$ST" init >/dev/null || exit 103
  run_r14 initial-full full "$F14_P2_ONLY" rc1 >/dev/null || exit 104
  h_rc1=$(git rev-parse HEAD)
  printf 'rc2\n' >> app.txt && git commit -qam rc2
  run_r14 incremental incremental "$F14_P2_REOPEN" rc2 "$h_rc1" >/dev/null || exit 105
  h_rc2=$(git rev-parse HEAD)
  printf 'rc3\n' >> app.txt && git commit -qam rc3
  rc_r3=$(run_r14 incremental incremental "$F14_P2_REOPEN" rc3 "$h_rc2") || exit 106
  [ -n "$(printf '%s\n' "$rc_r3" | kv REOPEN_BREACHED)" ] || exit 107
  dfp_rc=$(printf '%s\n' "$rc_r3" | kv DISPUTE_FP)
  bash "$ST" adjudicate-scope "$dfp_rc" --classes C1 --decision out-of-scope --user-confirmed \
    --reason "excluded by user" --evidence "app.txt:2" --scope-boundary "Ignore formatting edge" --base main >/dev/null || exit 108
  nx_rc=$(bash "$ST" next --base main) || exit 109
  [ "$(printf '%s\n' "$nx_rc" | kv PURPOSE)" = "confirmation-full" ] || exit 110

  # 14g. Opt-in /t3-autonomous-mode compatibility (--autonomous-session on adjudicate-scope)
  git checkout -q -b feat/s14-auto-adjudicate main
  printf 'auto1\n' >> app.txt && git commit -qam auto1
  bash "$ST" init >/dev/null || exit 111
  a_auto=$(run_r14 initial-full full "$F14_P0_ONLY" auto1) || exit 112
  dfp_auto=$(printf '%s\n' "$a_auto" | kv DISPUTE_FP)
  # Reject both --user-confirmed and --autonomous-session together, and reject malformed session IDs
  if bash "$ST" adjudicate-scope "$dfp_auto" --classes C1 --decision out-of-scope --user-confirmed --autonomous-session "auto-20261214T112000Z-aaaa1111" --reason "r" --evidence "e" --scope-boundary "b" --base main >/dev/null 2>&1; then exit 113; fi
  if bash "$ST" adjudicate-scope "$dfp_auto" --classes C1 --decision out-of-scope --autonomous-session "../evil" --reason "r" --evidence "e" --scope-boundary "b" --base main >/dev/null 2>&1; then exit 114; fi
  if bash "$ST" adjudicate-scope "$dfp_auto" --classes C1 --decision out-of-scope --autonomous-session "ab" --reason "r" --evidence "e" --scope-boundary "b" --base main >/dev/null 2>&1; then exit 115; fi
  # Valid --autonomous-session succeeds, prints AUTONOMOUS_SESSION=, logs autonomous-mode session in ledger & scope-whitelist, and converges
  auto_out=$(bash "$ST" adjudicate-scope "$dfp_auto" --classes C1 --decision out-of-scope \
    --autonomous-session "auto-20261214T112000Z-aaaa1111" \
    --reason "outside local developer CLI threat model" --evidence "app.txt:1 not an OS sandbox" \
    --scope-boundary "No local root sandbox hardening" --base main) || exit 116
  [ "$(printf '%s\n' "$auto_out" | kv AUTONOMOUS_SESSION)" = "auto-20261214T112000Z-aaaa1111" ] || exit 117
  [ "$(printf '%s\n' "$auto_out" | kv CLEAN_STREAK)" = "2" ] || exit 118
  [ "$(printf '%s\n' "$auto_out" | kv NEXT_ACTION)" = "converged" ] || exit 119
  led_auto=$(bash "$ST" paths | kv LEDGER)
  sdir_auto=$(bash "$ST" paths | kv STATE_DIR)
  grep -q "scope-excluded (autonomous-mode session auto-20261214T112000Z-aaaa1111" "$led_auto" || exit 120
  grep -q "autonomous-mode session auto-20261214T112000Z-aaaa1111" "$sdir_auto/scope-whitelist.md" || exit 121
  bash "$ST" mark-converged --base main >/dev/null || exit 122
  bash "$ST" verify-final-gate --base main >/dev/null || exit 123

  # 14h. Synchronize dispute_pending_{p1,other} with downgrade-p1 when switching between downgrade-p1 and adjudicate-scope
  F14_P1_P2="$TMP/s14-p1-p2.json"
  cat > "$F14_P1_P2" <<'JSON'
{"summary":"late p1 and p2","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Late P1 copy","location":"app.txt:1","pattern":"copy","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"},{"severity":"P2","reopens":"","title":"Late P2 edge","location":"app.txt:2","pattern":"edge","still_wrong":"","instances":["app.txt:2"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  git checkout -q -b feat/s14-p1-sync main
  printf 'ps1\n' >> app.txt && git commit -qam ps1
  bash "$ST" init >/dev/null || exit 124
  run_r14 initial-full full "$F14_P2_ONLY" ps1 >/dev/null || exit 125
  printf 'ps2\n' >> app.txt && git commit -qam ps2
  run_r14 full full "$F14_P2_ONLY" ps2 >/dev/null || exit 126
  printf 'ps3\n' >> app.txt && git commit -qam ps3
  ps_r3=$(run_r14 full full "$F14_P1_P2" ps3) || exit 127
  p1_fp_ps=$(printf '%s\n' "$ps_r3" | kv P1_APPEAL_FP)
  p1_cls_ps=$(printf '%s\n' "$ps_r3" | kv P1_APPEAL_CLASSES)
  dfp_ps=$(printf '%s\n' "$ps_r3" | kv DISPUTE_FP)
  dcls_ps=$(printf '%s\n' "$ps_r3" | kv DISPUTE_CLASSES)
  p2_cls_ps=$(printf '%s' "$dcls_ps" | tr ',' '\n' | grep -vx "$p1_cls_ps" | head -n 1)
  [ -n "$p1_fp_ps" ] && [ -n "$p1_cls_ps" ] && [ -n "$dfp_ps" ] && [ -n "$p2_cls_ps" ] || exit 128
  # Downgrade the P1 -> then exclude the P2 via adjudicate-scope -> remaining downgraded class MUST stay RISK_ACCEPTABLE=1 (NOT P1!)
  bash "$ST" downgrade-p1 "$p1_fp_ps" --classes "$p1_cls_ps" --base main --reason "user confirmed copy only" >/dev/null || exit 129
  ps_adj=$(bash "$ST" adjudicate-scope "$dfp_ps" --classes "$p2_cls_ps" --decision out-of-scope --user-confirmed \
    --reason "out of scope" --evidence "app.txt:2" --scope-boundary "Ignore P2 edge" --base main) || exit 130
  [ "$(printf '%s\n' "$ps_adj" | kv RISK_ACCEPTABLE)" = "1" ] || exit 131
  [ "$(printf '%s\n' "$ps_adj" | kv RISK_CLASSES)" = "$p1_cls_ps" ] || exit 132
  dg_ps=$(bash "$ST" diagnose --base main) || exit 133
  [ "$(printf '%s\n' "$dg_ps" | kv P1_APPEAL_ELIGIBLE)" = "0" ] || exit 134
  [ "$(printf '%s\n' "$dg_ps" | kv RISK_ACCEPTABLE)" = "1" ] || exit 135
  [ "$(printf '%s\n' "$dg_ps" | kv RISK_CLASSES)" = "$p1_cls_ps" ] || exit 136
)
expect "section 14 review boundary injection, anti-over-engineering & DIFF_BLOAT_WARNING, adjudicate-scope, and standard tier" "0" "$?"

# --- 15. Step 8.0 deterministic non-rule doc post-rebase fast-pass ---
(
  export T3_CR_LOOP_CONFIG="$TMP/u15-default.json"
  R15="$TMP/repo15"
  mkdir -p "$R15/docs" "$R15/src"
  cd "$R15" || exit 1
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Tester
  printf 'v0\n' > app.txt
  printf '# REVIEW\n\n## rule-1\nKeep invariants.\n' > REVIEW.md
  printf '# Existing doc\nline 1\nline 2\nline 3\nline 4\nline 5\nline 6\nline 7\nline 8\nline 9\nline 10\nline 11\nline 12\n' > docs/shared.md
  printf '# Old doc\nhello\n' > docs/old-doc.md
  printf '# Plain\nplain\n' > docs/plain.md
  printf 'export const x = 1;\n' > src/old.ts
  git add . && git commit -qm base

  F15_CLEAN="$TMP/s15-clean.json"
  printf '{"summary":"Clean.","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}\n' > "$F15_CLEAN"
  OWNER="owner-s15"

  run_r15() {
    _p="$1"; _m="$2"; _f="$3"; _tag="$4"
    _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main --slots s1 --owner "$OWNER") || return 1
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 1
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t15-$_tag" --child-thread-id "ct15-$_tag" >/dev/null || return 1
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t15-$_tag" --input "$_f" >/dev/null || return 1
    bash "$ST" finish "$_rd" --merged "$_f"
  }

  converge_branch15() {
    _tag="$1"
    bash "$ST" init >/dev/null || return 1
    run_r15 initial-full full "$F15_CLEAN" "${_tag}-1" >/dev/null || return 1
    run_r15 confirmation-full full "$F15_CLEAN" "${_tag}-2" >/dev/null || return 1
    bash "$ST" mark-converged --base main >/dev/null || return 1
  }

  # 15a. Pure .trellis/tasks/ + docs/ + README_CN.md + CHANGELOG.md + doc-to-doc rename -> FAST_PASS=1, mark-converged --post-rebase-fast-pass & verify-final-gate pass!
  OLD_BASE=$(git rev-parse main)
  git checkout -q -b feat/s15-happy main
  printf 'feat_line_1\n' >> app.txt
  git commit -qam "feat: app change"
  PRE_HEAD=$(git rev-parse HEAD)
  converge_branch15 happy || exit 10

  git checkout -q main
  mkdir -p .trellis/tasks/archive/2026-12/01-task docs/images
  printf '# PRD\n' > .trellis/tasks/archive/2026-12/01-task/prd.md
  printf '{"id":"01"}\n' > .trellis/tasks/archive/2026-12/01-task/task.json
  printf '{"file":"a"}\n' > .trellis/tasks/archive/2026-12/01-task/implement.jsonl
  printf '# Guide\n' > "docs/my spaced guide.md"
  printf '<svg/>\n' > docs/images/flow.svg
  printf '# README CN\n' > README_CN.md
  printf '# CHANGELOG\n' > CHANGELOG.md
  git mv docs/old-doc.md docs/new-doc.md
  git add . && git commit -qm "docs: archive task and update docs"
  NEW_BASE=$(git rev-parse main)

  git checkout -q feat/s15-happy
  git rebase -q main || exit 11
  POST_HEAD=$(git rev-parse HEAD)

  # Must succeed even from a subdirectory with diff.relative=true
  git config diff.relative true
  prc_ok=$( (cd src && bash "$ST" post-rebase-check --old-base "$OLD_BASE" --new-base "$NEW_BASE" --pre-head "$PRE_HEAD" --head "$POST_HEAD") ); rc_ok=$?
  git config --unset diff.relative
  [ "$rc_ok" -eq 0 ] || exit 12
  [ "$(printf '%s\n' "$prc_ok" | kv FAST_PASS)" = "1" ] || exit 13
  [ "$(printf '%s\n' "$prc_ok" | kv REASON)" = "ok" ] || exit 14
  [ "$(printf '%s\n' "$prc_ok" | kv RULE_ONLY_REBASE)" = "0" ] || exit 15
  [ "$(printf '%s\n' "$prc_ok" | kv RULES_NEED_HUMAN)" = "0" ] || exit 16
  [ "$(printf '%s\n' "$prc_ok" | kv BASE_FILES_COUNT)" = "8" ] || exit 17
  printf '%s\n' "$prc_ok" | grep -q 'BASE_FILE| .*docs/old-doc.md -> docs/new-doc.md' || exit 18

  # Flag conflict / dirty tree / target-base mismatch guards on mark-converged --post-rebase-fast-pass
  if bash "$ST" mark-converged --post-rebase --post-rebase-fast-pass --base "$NEW_BASE" >/dev/null 2>&1; then exit 19; fi
  if bash "$ST" mark-converged --post-rebase-fast-pass --base "$NEW_BASE" --round r1 >/dev/null 2>&1; then exit 20; fi
  printf 'dirty\n' >> app.txt
  if bash "$ST" mark-converged --post-rebase-fast-pass --base "$NEW_BASE" >/dev/null 2>&1; then exit 21; fi
  git checkout -- app.txt
  bash "$ST" release-state set rel_pre_rebase_head="$PRE_HEAD" rel_target_base_sha="$OLD_BASE" rel_rebased_in_8_0=1 >/dev/null || exit 22
  if bash "$ST" mark-converged --post-rebase-fast-pass --base "$NEW_BASE" >/dev/null 2>&1; then exit 23; fi
  # Shared target-base mismatch must block Step 5b post-rebase-confirmation prepare AND Step 8.1 verify-final-gate until restored
  if bash "$ST" prepare --purpose post-rebase-confirmation --mode full --base "$NEW_BASE" --slots s1 --owner "$OWNER" >/dev/null 2>&1; then exit 113; fi
  if bash "$ST" verify-final-gate --base "$NEW_BASE" --head "$POST_HEAD" >/dev/null 2>&1; then exit 98; fi
  bash "$ST" release-state set rel_pre_rebase_head="$PRE_HEAD" rel_target_base_sha="$NEW_BASE" rel_rebased_in_8_0=1 >/dev/null || exit 24

  # Execute mark-converged --post-rebase-fast-pass and verify ledger audit + next + verify-final-gate
  mc_fp=$(bash "$ST" mark-converged --post-rebase-fast-pass --base "$NEW_BASE") || exit 25
  [ "$(printf '%s\n' "$mc_fp" | kv CONVERGED)" = "$POST_HEAD" ] || exit 26
  [ "$(printf '%s\n' "$mc_fp" | kv BASE_SHA)" = "$NEW_BASE" ] || exit 27
  [ "$(printf '%s\n' "$mc_fp" | kv POST_REBASE_FAST_PASS)" = "1" ] || exit 28
  led15=$(bash "$ST" paths | kv LEDGER)
  grep -q 'post-rebase fast-pass' "$led15" || exit 29
  grep -q 'no full model round' "$led15" || exit 30
  grep -q 'docs/my spaced guide.md' "$led15" || exit 31
  grep -q '.trellis/tasks/archive/2026-12/01-task/prd.md' "$led15" || exit 32
  if grep -q '1-round full confirmation' "$led15"; then exit 33; fi

  nx15=$(bash "$ST" next --base "$NEW_BASE") || exit 34
  [ "$(printf '%s\n' "$nx15" | kv PURPOSE)" = "converged" ] || exit 35
  [ "$(printf '%s\n' "$nx15" | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 36
  [ "$(printf '%s\n' "$nx15" | kv POST_REBASE_FAST_PASS)" = "1" ] || exit 37

  vfg15=$(bash "$ST" verify-final-gate --base "$NEW_BASE" --head "$POST_HEAD") || exit 38
  [ "$(printf '%s\n' "$vfg15" | kv FINAL_GATE_OK)" = "1" ] || exit 39
  [ "$(printf '%s\n' "$vfg15" | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 40
  [ "$(printf '%s\n' "$vfg15" | kv POST_REBASE_FAST_PASS)" = "1" ] || exit 41

  # Policy change (SKIP_P3=0) must invalidate fast-pass convergence
  if CR_LOOP_SKIP_P3=0 bash "$ST" verify-final-gate --base "$NEW_BASE" --head "$POST_HEAD" >/dev/null 2>&1; then exit 42; fi

  # Second consecutive pure-doc rebase chains cleanly from post_rebase_confirmed_*!
  git checkout -q main
  printf 'more docs\n' >> docs/new-doc.md && git commit -qam "docs: second doc commit"
  NEW_BASE2=$(git rev-parse main)
  git checkout -q feat/s15-happy
  git rebase -q main || exit 43
  POST_HEAD2=$(git rev-parse HEAD)
  bash "$ST" release-state set rel_target_base_sha="$NEW_BASE2" rel_rebased_in_8_0=1 >/dev/null || exit 44
  bash "$ST" mark-converged --post-rebase-fast-pass --base "$NEW_BASE2" >/dev/null || exit 45
  bash "$ST" verify-final-gate --base "$NEW_BASE2" --head "$POST_HEAD2" >/dev/null || exit 46

  # Advancing HEAD with a code fix after fast-pass invalidates convergence and refuses fast-pass
  printf 'fix_after_fp\n' >> app.txt && git commit -qam "fix: step8 fix"
  if bash "$ST" verify-final-gate --base "$NEW_BASE2" >/dev/null 2>&1; then exit 47; fi
  if bash "$ST" mark-converged --post-rebase-fast-pass --base "$NEW_BASE2" >/dev/null 2>&1; then exit 48; fi

  # Converge one shared branch for the fail-closed rejection matrix (each rejected
  # mark-converged --post-rebase-fast-pass must refuse cleanly without mutating state)
  git checkout -q -b feat/s15-reject-matrix main || exit 49
  REJ_OLD=$(git rev-parse main)
  printf 'branch_reject_matrix\n' >> app.txt && git commit -qam "feat: reject matrix" || exit 49
  REJ_PRE=$(git rev-parse HEAD)
  converge_branch15 rej-matrix || exit 49

  assert_reject_case() {
    _cname="$1"; _exp_reason="$2"; _exp_rule_only="$3"; _setup_main_cmd="$4"; _post_rebase_cmd="${5:-}"
    git checkout -q -b "base/s15-$_cname" "$REJ_OLD" || return 1
    eval "$_setup_main_cmd" || return 1
    _new=$(git rev-parse HEAD)
    git checkout -q feat/s15-reject-matrix || return 1
    git reset -q --hard "$REJ_PRE" || return 1
    git rebase -q "$_new" || return 1
    if [ -n "$_post_rebase_cmd" ]; then
      eval "$_post_rebase_cmd" || return 1
    fi
    _hd=$(git rev-parse HEAD)
    _out=$(bash "$ST" post-rebase-check --old-base "$REJ_OLD" --new-base "$_new" --pre-head "$REJ_PRE" --head "$_hd"); _rc=$?
    [ "$_rc" -eq 1 ] || { printf 'case %s: expected rc=1 got %s\n' "$_cname" "$_rc" >&2; return 1; }
    [ "$(printf '%s\n' "$_out" | kv FAST_PASS)" = "0" ] || { printf 'case %s: expected FAST_PASS=0\n' "$_cname" >&2; return 1; }
    [ "$(printf '%s\n' "$_out" | kv REASON)" = "$_exp_reason" ] || { printf 'case %s: expected REASON=%s got %s\n' "$_cname" "$_exp_reason" "$(printf '%s\n' "$_out" | kv REASON)" >&2; return 1; }
    [ "$(printf '%s\n' "$_out" | kv RULE_ONLY_REBASE)" = "$_exp_rule_only" ] || { printf 'case %s: expected RULE_ONLY_REBASE=%s got %s\n' "$_cname" "$_exp_rule_only" "$(printf '%s\n' "$_out" | kv RULE_ONLY_REBASE)" >&2; return 1; }
    # mark-converged --post-rebase-fast-pass MUST also refuse independently and preserve prior convergence!
    if bash "$ST" mark-converged --post-rebase-fast-pass --base "$_new" >/dev/null 2>&1; then
      printf 'case %s: mark-converged --post-rebase-fast-pass unexpectedly succeeded\n' "$_cname" >&2
      return 1
    fi
    _rs_chk=$(CR_LOOP_SKIP_P3=1 bash "$ST" release-state get) || return 1
    [ "$(printf '%s\n' "$_rs_chk" | kv CONVERGED_HEAD)" = "$REJ_PRE" ] || { printf 'case %s: state mutated on reject\n' "$_cname" >&2; return 1; }
    return 0
  }

  # 15b. Authoritative rule files MUST ALWAYS fail closed (root, docs/, .trellis/tasks/, case-variant, renames)
  assert_reject_case "rule-root" "rule-file-changed" "1" \
    'printf "new rule\n" >> REVIEW.md && git commit -qam "rules: update root REVIEW.md"' || exit 49
  assert_reject_case "rule-in-docs" "rule-file-changed" "1" \
    'printf "# Sub Review\n" > docs/REVIEW.md && git add docs/REVIEW.md && git commit -qm "rules: docs/REVIEW.md"' || exit 50
  assert_reject_case "rule-agents-trellis" "rule-file-changed" "1" \
    'mkdir -p .trellis/tasks/02-t && printf "# Agents\n" > .trellis/tasks/02-t/AGENTS.md && git add . && git commit -qm "rules: AGENTS.md in trellis"' || exit 51
  assert_reject_case "rule-claude-sub" "rule-file-changed" "1" \
    'mkdir -p sub && printf "# Claude\n" > sub/CLAUDE.md && git add . && git commit -qm "rules: sub/CLAUDE.md"' || exit 52
  assert_reject_case "rule-override" "rule-file-changed" "1" \
    'printf "# Override\n" > docs/AGENTS.override.md && git add . && git commit -qm "rules: AGENTS.override.md"' || exit 53
  assert_reject_case "rule-mixedcase" "rule-file-changed" "1" \
    'printf "# Case\n" > docs/Review.md && git add . && git commit -qm "rules: docs/Review.md"' || exit 54
  assert_reject_case "rule-rename-to" "rule-file-changed" "1" \
    'git mv docs/plain.md docs/REVIEW.md && git commit -qm "rules: rename doc to REVIEW.md"' || exit 55
  assert_reject_case "rule-rename-from" "rule-file-changed" "1" \
    'git mv REVIEW.md docs/archived-review.md && git commit -qm "rules: rename REVIEW.md to docs"' || exit 56

  # 15c. Policy / CI / scripts / source / non-doc extension / symlink / executable MUST fail closed
  assert_reject_case "cr-config" "blacklisted-path" "0" \
    'printf "{\"knobs\":{\"skipP3\":0}}\n" > .t3-cr-loop.json && git add . && git commit -qm "cfg: cr-loop"' || exit 57
  assert_reject_case "test-policy" "blacklisted-path" "0" \
    'printf "{}\n" > .t3-test-policy.json && git add . && git commit -qm "cfg: test-policy"' || exit 58
  assert_reject_case "github-wf" "blacklisted-path" "0" \
    'mkdir -p .github/workflows && printf "name: ci\n" > .github/workflows/ci.yml && git add . && git commit -qm "ci: workflow"' || exit 59
  assert_reject_case "scripts-dir" "blacklisted-path" "0" \
    'mkdir -p scripts && printf "echo hi\n" > scripts/run.sh && git add . && git commit -qm "scripts: add"' || exit 60
  assert_reject_case "docs-scripts" "blacklisted-path" "0" \
    'mkdir -p docs/scripts && printf "# hi\n" > docs/scripts/gen.md && git add . && git commit -qm "docs/scripts"' || exit 61
  assert_reject_case "src-file" "non-doc-path" "0" \
    'printf "export const y = 2;\n" > src/other.ts && git add . && git commit -qm "feat: src file"' || exit 62
  assert_reject_case "trellis-spec" "non-doc-path" "0" \
    'mkdir -p .trellis/spec && printf "# Spec\n" > .trellis/spec/backend.md && git add . && git commit -qm "spec: trellis spec"' || exit 63
  assert_reject_case "docs-script-ext" "non-doc-path" "0" \
    'printf "#!/bin/sh\necho hi\n" > docs/helper.sh && git add . && git commit -qm "docs: shell script"' || exit 64
  assert_reject_case "docs-symlink" "non-regular-file-mode" "0" \
    'ln -s ../REVIEW.md docs/link.md && git add docs/link.md && git commit -qm "docs: symlink"' || exit 65
  assert_reject_case "docs-exec" "non-regular-file-mode" "0" \
    'printf "# exec\n" > docs/exec.md && chmod +x docs/exec.md && git add docs/exec.md && git commit -qm "docs: exec mode"' || exit 66

  # 15d. Renames involving non-whitelisted paths MUST fail closed
  assert_reject_case "rename-out" "non-doc-path" "0" \
    'git mv docs/plain.md src/plain.md && git commit -qm "rename: docs to src"' || exit 67
  assert_reject_case "rename-in" "non-doc-path" "0" \
    'git mv src/old.ts docs/old.md && git commit -qm "rename: src to docs"' || exit 68

  # 15e. Path overlap (direct + rename endpoint) & 1-byte patch drift (content AND whitespace-only!)
  git checkout -q -b feat/s15-overlap main
  OV_OLD=$(git rev-parse main)
  printf 'branch_tail\n' >> docs/shared.md && git commit -qam "docs: branch tail"
  OV_PRE=$(git rev-parse HEAD)
  converge_branch15 overlap || exit 69
  git checkout -q -b base/s15-overlap main
  perl -i -pe 's/^# Existing doc$/# Updated doc title/' docs/shared.md
  git commit -qam "docs: base header"
  OV_NEW=$(git rev-parse HEAD)
  git checkout -q feat/s15-overlap
  git rebase -q "$OV_NEW" || exit 70
  OV_HD=$(git rev-parse HEAD)
  ov_out=$(bash "$ST" post-rebase-check --old-base "$OV_OLD" --new-base "$OV_NEW" --pre-head "$OV_PRE" --head "$OV_HD"); ov_rc=$?
  [ "$ov_rc" -eq 1 ] && [ "$(printf '%s\n' "$ov_out" | kv REASON)" = "path-overlap" ] || exit 71
  if bash "$ST" mark-converged --post-rebase-fast-pass --base "$OV_NEW" >/dev/null 2>&1; then exit 72; fi

  # Rename-endpoint overlap: base renames docs/plain.md -> docs/renamed-plain.md while branch edited docs/plain.md (checked directly via post-rebase-check!)
  git checkout -q -b feat/s15-ren-ov main
  ROV_OLD=$(git rev-parse main)
  printf 'branch edit\n' >> docs/plain.md && git commit -qam "docs: edit plain"
  ROV_PRE=$(git rev-parse HEAD)
  git checkout -q -b base/s15-ren-ov main
  git mv docs/plain.md docs/renamed-plain.md && git commit -qm "docs: rename plain"
  ROV_NEW=$(git rev-parse HEAD)
  git checkout -q feat/s15-ren-ov
  git rebase -q "$ROV_NEW" || exit 84
  ROV_HD=$(git rev-parse HEAD)
  rov_out=$(bash "$ST" post-rebase-check --old-base "$ROV_OLD" --new-base "$ROV_NEW" --pre-head "$ROV_PRE" --head "$ROV_HD"); rov_rc=$?
  [ "$rov_rc" -eq 1 ] && [ "$(printf '%s\n' "$rov_out" | kv REASON)" = "path-overlap" ] || exit 85

  # 1-byte content drift & 1-byte whitespace-only drift after clean doc rebase
  assert_reject_case "drift-byte" "patch-drift" "0" \
    'printf "# Doc\n" > docs/drift1.md && git add . && git commit -qm "docs: drift1"' \
    'printf "X" >> app.txt && git commit -qa --amend --no-edit' || exit 73
  assert_reject_case "drift-ws" "patch-drift" "0" \
    'printf "# Doc\n" > docs/drift2.md && git add . && git commit -qm "docs: drift2"' \
    'perl -i -pe "s/branch_reject_matrix/branch_reject_matrix /" app.txt && git commit -qa --amend --no-edit' || exit 74

  # 15f. Non-ancestor / target rewind / same base / branch unconfirmed rules / pure read-only on uninit branch
  git checkout -q -b feat/s15-rewind main
  RW_OLD=$(git rev-parse main)
  printf 'rw\n' >> app.txt && git commit -qam "feat: rw"
  RW_PRE=$(git rev-parse HEAD)
  converge_branch15 rewind || exit 75
  RW_PARENT=$(git rev-parse "${RW_OLD}~1")
  rw_out=$(bash "$ST" post-rebase-check --old-base "$RW_OLD" --new-base "$RW_PARENT" --pre-head "$RW_PRE" --head "$RW_PRE"); rw_rc=$?
  [ "$rw_rc" -eq 1 ] && [ "$(printf '%s\n' "$rw_out" | kv REASON)" = "non-ancestor-base" ] || exit 76
  if bash "$ST" mark-converged --post-rebase-fast-pass --base "$RW_PARENT" >/dev/null 2>&1; then exit 77; fi

  same_out=$(bash "$ST" post-rebase-check --old-base "$RW_OLD" --new-base "$RW_OLD" --pre-head "$RW_PRE" --head "$RW_PRE"); same_rc=$?
  [ "$same_rc" -eq 1 ] && [ "$(printf '%s\n' "$same_out" | kv REASON)" = "empty-base-diff" ] || exit 78

  # Branch with unconfirmed rule edit (RULES_NEED_HUMAN=1) -> rejected
  git checkout -q -b feat/s15-unacked-rules main
  UR_OLD=$(git rev-parse main)
  printf '# Rewritten review rules\n' > REVIEW.md
  git commit -qam "rules: rewrite REVIEW.md on branch"
  UR_PRE=$(git rev-parse HEAD)
  git checkout -q -b base/s15-unacked-rules main
  printf '# Doc\n' > docs/unacked.md && git add . && git commit -qm "docs: unacked"
  UR_NEW=$(git rev-parse HEAD)
  git checkout -q feat/s15-unacked-rules
  git rebase -q "$UR_NEW" || exit 79
  UR_HD=$(git rev-parse HEAD)
  sdir_ur="$(git rev-parse --git-common-dir)/t3-cr-loop/feat__s15-unacked-rules"
  ur_out=$(bash "$ST" post-rebase-check --old-base "$UR_OLD" --new-base "$UR_NEW" --pre-head "$UR_PRE" --head "$UR_HD"); ur_rc=$?
  [ "$ur_rc" -eq 1 ] || exit 80
  [ "$(printf '%s\n' "$ur_out" | kv REASON)" = "branch-rules-need-human" ] || exit 81
  [ "$(printf '%s\n' "$ur_out" | kv RULES_NEED_HUMAN)" = "1" ] || exit 82
  # Pure read-only: post-rebase-check on uninitialized branch creates ZERO state/lock files!
  [ ! -e "$sdir_ur" ] && [ ! -e "$sdir_ur.lock" ] || exit 83

  # Once the branch rule edit is explicitly acked via ack-rules and converged, a pure-doc rebase passes!
  git checkout -q -b feat/s15-acked-rules main
  AR_OLD=$(git rev-parse main)
  printf '# Rewritten review rules\n' > REVIEW.md
  git commit -qam "rules: rewrite REVIEW.md on branch"
  AR_PRE=$(git rev-parse HEAD)
  bash "$ST" init >/dev/null || exit 86
  ar_r1=$(run_r15 initial-full full "$F15_CLEAN" ack1) || exit 87
  ar_fp=$(printf '%s\n' "$ar_r1" | kv RULES_FP)
  [ -n "$ar_fp" ] || exit 88
  bash "$ST" ack-rules "$ar_fp" --base main "approved rewrite" >/dev/null || exit 89
  run_r15 confirmation-full full "$F15_CLEAN" ack2 >/dev/null || exit 90
  bash "$ST" mark-converged --base main >/dev/null || exit 91
  git checkout -q -b base/s15-acked-rules main
  printf '# Doc\n' > docs/acked-ok.md && git add . && git commit -qm "docs: acked ok"
  AR_NEW=$(git rev-parse HEAD)
  git checkout -q feat/s15-acked-rules
  git rebase -q "$AR_NEW" || exit 92
  AR_HD=$(git rev-parse HEAD)
  ar_out=$(bash "$ST" post-rebase-check --old-base "$AR_OLD" --new-base "$AR_NEW" --pre-head "$AR_PRE" --head "$AR_HD") || exit 93
  [ "$(printf '%s\n' "$ar_out" | kv FAST_PASS)" = "1" ] || exit 94
  [ "$(printf '%s\n' "$ar_out" | kv RULES_NEED_HUMAN)" = "0" ] || exit 95
  bash "$ST" mark-converged --post-rebase-fast-pass --base "$AR_NEW" >/dev/null || exit 96
  bash "$ST" verify-final-gate --base "$AR_NEW" --head "$AR_HD" >/dev/null || exit 97

  # 15g. >200 compliant doc files: post-rebase-check summarizes (200 cap) while ledger.md records COMPLETE file list (no truncation!)
  git checkout -q -b feat/s15-bulk-docs main
  BK_OLD=$(git rev-parse main)
  printf 'bulk_feat\n' >> app.txt && git commit -qam "feat: bulk"
  BK_PRE=$(git rev-parse HEAD)
  converge_branch15 bulk || exit 99
  git checkout -q -b base/s15-bulk-docs main
  mkdir -p docs/bulk
  perl -e 'for my $i (1..205) { my $f = sprintf("docs/bulk/doc-%03d.md", $i); open my $fh, ">", $f or die; print $fh "# Doc $i\n"; close $fh; }'
  git add docs/bulk && git commit -qm "docs: 205 bulk docs"
  BK_NEW=$(git rev-parse HEAD)
  git checkout -q feat/s15-bulk-docs
  git rebase -q "$BK_NEW" || exit 100
  BK_HD=$(git rev-parse HEAD)
  bk_chk=$(bash "$ST" post-rebase-check --old-base "$BK_OLD" --new-base "$BK_NEW" --pre-head "$BK_PRE" --head "$BK_HD") || exit 101
  [ "$(printf '%s\n' "$bk_chk" | kv FAST_PASS)" = "1" ] || exit 102
  [ "$(printf '%s\n' "$bk_chk" | kv BASE_FILES_COUNT)" = "205" ] || exit 103
  printf '%s\n' "$bk_chk" | grep -q 'BASE_FILE| \.\.\. (+5 more)' || exit 104
  bash "$ST" mark-converged --post-rebase-fast-pass --base "$BK_NEW" >/dev/null || exit 105
  led_bk=$(bash "$ST" paths | kv LEDGER)
  grep -q 'docs/bulk/doc-001.md' "$led_bk" || exit 106
  grep -q 'docs/bulk/doc-205.md' "$led_bk" || exit 107
  if grep -q '(+5 more)' "$led_bk"; then exit 108; fi

  # 15h. Git < 2.31 fallback: cmd_post_rebase_check still resolves STATE_DIR and reads rules_ack_fp / pending.tx when --path-format=absolute fails
  REAL_GIT=$(command -v git)
  SHIM_BIN="$TMP/git-old-shim"
  mkdir -p "$SHIM_BIN"
  cat > "$SHIM_BIN/git" <<EOF
#!/usr/bin/env bash
for a in "\$@"; do
  if [ "\$a" = "--path-format=absolute" ]; then
    exit 129
  fi
done
exec "$REAL_GIT" "\$@"
EOF
  chmod +x "$SHIM_BIN/git"
  git checkout -q feat/s15-acked-rules
  ar_old_git=$(PATH="$SHIM_BIN:$PATH" bash "$ST" post-rebase-check --old-base "$AR_OLD" --new-base "$AR_NEW" --pre-head "$AR_PRE" --head "$AR_HD") || exit 109
  [ "$(printf '%s\n' "$ar_old_git" | kv FAST_PASS)" = "1" ] || exit 110
  [ "$(printf '%s\n' "$ar_old_git" | kv RULES_NEED_HUMAN)" = "0" ] || exit 111
  # Verify pending.tx is also detected through the Git < 2.31 fallback
  sdir_ar=$(bash "$ST" paths | kv STATE_DIR)
  : > "$sdir_ar/pending.tx"
  ptx_old_git=$(PATH="$SHIM_BIN:$PATH" bash "$ST" post-rebase-check --old-base "$AR_OLD" --new-base "$AR_NEW" --pre-head "$AR_PRE" --head "$AR_HD"); ptx_rc=$?
  rm -f "$sdir_ar/pending.tx"
  [ "$ptx_rc" -eq 1 ] && [ "$(printf '%s\n' "$ptx_old_git" | kv REASON)" = "pending-tx-recovery-needed" ] || exit 112
)
expect "section 15 Step 8.0 deterministic non-rule doc post-rebase fast-pass and fail-closed rule/blacklist/overlap/drift guards" "0" "$?"

# Section 16: Branch-level cross-cycle hard cap (CR_LOOP_MAX_CYCLES) & high-risk early 4r (RISK_PROMPT_ROUND=2)
(
  export T3_CR_LOOP_CONFIG="$TMP/u16-default.json"
  R15="$TMP/repo16-max-cycles"
  mkdir -p "$R15"
  cd "$R15" || exit 1
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Tester
  printf 'v0\n' > app.txt
  git add app.txt && git commit -qm base

  F15_CLEAN="$TMP/s16m-clean.json"
  F15_P2="$TMP/s16m-p2.json"
  F15_P2_REO_C1="$TMP/s16m-p2-reo-c1.json"
  F15_P1_P2="$TMP/s16m-p1-p2.json"
  cat > "$F15_CLEAN" <<'JSON'
{"summary":"clean","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F15_P2" <<'JSON'
{"summary":"single p2","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Narrow P2 edge case","location":"app.txt:2","pattern":"narrow edge","still_wrong":"","instances":["app.txt:2"],"fix":"guard","prevent":"test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F15_P2_REO_C1" <<'JSON'
{"summary":"reopened p2","verdict":"findings","findings":[{"severity":"P2","reopens":"C1","title":"Narrow P2 edge case","location":"app.txt:2","pattern":"narrow edge","still_wrong":"still open","instances":["app.txt:2"],"fix":"guard","prevent":"test"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F15_P1_P2" <<'JSON'
{"summary":"p1 and p2","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Core regression","location":"app.txt:1","pattern":"broken contract","still_wrong":"","instances":["app.txt:1"],"fix":"fix","prevent":"test"},{"severity":"P2","reopens":"","title":"Narrow P2 edge","location":"app.txt:2","pattern":"narrow edge","still_wrong":"","instances":["app.txt:2"],"fix":"guard","prevent":"test"}],"step_back":[],"out_of_scope":[]}
JSON

  run_r15() {
    _p="$1"; _m="$2"; _f="$3"; _tag="$4"; _s="${5:-}"
    _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main ${_s:+--since "$_s"} --slots s1 --owner "$OWNER") || return 1
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 1
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t15-$_tag" --child-thread-id "ct15-$_tag" >/dev/null || return 1
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t15-$_tag" --input "$_f" >/dev/null || return 1
    bash "$ST" finish "$_rd" --merged "$_f"
  }

  # 15a. high-risk Round 2 P0=0, P1=0, P2>0 triggers RISK_PROMPT_MANDATORY=1; accept-risk still requires confirmation-full
  git checkout -q -b feat/s15-high-risk-4r main
  printf 'hr1\n' >> app.txt && git commit -qam hr1
  in15=$(bash "$ST" init --tier high-risk) || exit 10
  [ "$(printf '%s\n' "$in15" | kv CR_LOOP_TIER)" = "high-risk" ] || exit 11
  [ "$(printf '%s\n' "$in15" | kv RISK_PROMPT_ROUND)" = "2" ] || exit 12
  [ "$(printf '%s\n' "$in15" | kv MAX_CYCLES)" = "2" ] || exit 13
  [ "$(printf '%s\n' "$in15" | kv CYCLES_IN_BRANCH)" = "0/2" ] || exit 14
  hr_r1=$(run_r15 initial-full full "$F15_P2" hr1) || exit 15
  [ "$(printf '%s\n' "$hr_r1" | kv RISK_ACCEPTABLE)" = "1" ] || exit 16
  [ "$(printf '%s\n' "$hr_r1" | kv RISK_PROMPT_MANDATORY)" = "0" ] || exit 17
  [ "$(printf '%s\n' "$hr_r1" | kv CYCLES_IN_BRANCH)" = "1/2" ] || exit 18
  h_hr1=$(git rev-parse HEAD)
  printf 'hr2\n' >> app.txt && git commit -qam hr2
  hr_r2=$(run_r15 incremental incremental "$F15_P2" hr2 "$h_hr1") || exit 19
  [ "$(printf '%s\n' "$hr_r2" | kv RISK_ACCEPTABLE)" = "1" ] || exit 20
  [ "$(printf '%s\n' "$hr_r2" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 21
  rfp_hr2=$(printf '%s\n' "$hr_r2" | kv RISK_FP)
  ar_hr2=$(bash "$ST" accept-risk "$rfp_hr2" --all --base main --reason "user accepted narrow P2") || exit 22
  [ "$(printf '%s\n' "$ar_hr2" | kv NEXT_ACTION)" = "confirmation-full" ] || exit 23
  [ "$(printf '%s\n' "$ar_hr2" | kv CLEAN_STREAK)" = "1" ] || exit 24
  nx_hr_cf=$(bash "$ST" next --base main) || exit 25
  [ "$(printf '%s\n' "$nx_hr_cf" | kv PURPOSE)" = "confirmation-full" ] || exit 26
  # mark-converged MUST fail before confirmation-full passes!
  if bash "$ST" mark-converged --base main >/dev/null 2>&1; then exit 27; fi
  run_r15 confirmation-full full "$F15_CLEAN" hr3 >/dev/null || exit 28
  mc_hr=$(bash "$ST" mark-converged --base main) || exit 29
  [ "$(printf '%s\n' "$mc_hr" | kv CYCLES_COMPLETED)" = "1" ] || exit 30

  # 15a2. P1 present on high-risk Round 2 MUST NEVER open RISK_ACCEPTABLE or RISK_PROMPT_MANDATORY
  git checkout -q -b feat/s15-p1-guard main
  printf 'pg1\n' >> app.txt && git commit -qam pg1
  bash "$ST" init --tier high-risk >/dev/null || exit 31
  pg_r1=$(run_r15 initial-full full "$F15_P1_P2" pg1) || exit 32
  [ "$(printf '%s\n' "$pg_r1" | kv RISK_ACCEPTABLE)" = "0" ] || exit 33
  [ "$(printf '%s\n' "$pg_r1" | kv RISK_PROMPT_MANDATORY)" = "0" ] || exit 34
  h_pg1=$(git rev-parse HEAD)
  printf 'pg2\n' >> app.txt && git commit -qam pg2
  pg_r2=$(run_r15 incremental incremental "$F15_P1_P2" pg2 "$h_pg1") || exit 35
  [ "$(printf '%s\n' "$pg_r2" | kv RISK_ACCEPTABLE)" = "0" ] || exit 36
  [ "$(printf '%s\n' "$pg_r2" | kv RISK_PROMPT_MANDATORY)" = "0" ] || exit 37

  # 15b. confirmation-full & post-rebase-confirmation with reopened old P2 still trigger RISK_PROMPT_MANDATORY=1 and accept-risk -> converged
  git checkout -q -b feat/s15-confirm-reopen-p2 main
  printf 'cr1\n' >> app.txt && git commit -qam cr1
  bash "$ST" init --tier high-risk >/dev/null || exit 38
  run_r15 initial-full full "$F15_P2" cr1 >/dev/null || exit 39
  h_cr1=$(git rev-parse HEAD)
  printf 'cr2\n' >> app.txt && git commit -qam cr2
  run_r15 incremental incremental "$F15_CLEAN" cr2 "$h_cr1" >/dev/null || exit 40
  # confirmation-full reopens old P2 C1 -> CONFIRMATION_NEW_P2_ONLY=0 but RISK_PROMPT_MANDATORY=1!
  cf_reo=$(run_r15 confirmation-full full "$F15_P2_REO_C1" cr3) || exit 41
  [ "$(printf '%s\n' "$cf_reo" | kv CONFIRMATION_NEW_P2_ONLY)" = "0" ] || exit 42
  [ "$(printf '%s\n' "$cf_reo" | kv RISK_ACCEPTABLE)" = "1" ] || exit 43
  [ "$(printf '%s\n' "$cf_reo" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 44
  rfp_cf=$(printf '%s\n' "$cf_reo" | kv RISK_FP)
  ar_cf=$(bash "$ST" accept-risk "$rfp_cf" --all --base main --reason "user accepted reopened P2 on confirmation-full") || exit 45
  [ "$(printf '%s\n' "$ar_cf" | kv NEXT_ACTION)" = "converged" ] || exit 46
  bash "$ST" mark-converged --base main >/dev/null || exit 47
  # Advance main, rebase, and run post-rebase-confirmation (rounds_in_cycle=0->1) reopening old P2 C1!
  git checkout -q main
  printf 'main_s15\n' > main_s15.txt && git add main_s15.txt && git commit -qm main_s15
  git checkout -q feat/s15-confirm-reopen-p2
  git rebase -q main || exit 48
  pr_reo=$(run_r15 post-rebase-confirmation full "$F15_P2_REO_C1" cr4) || exit 49
  [ "$(printf '%s\n' "$pr_reo" | kv CONFIRMATION_NEW_P2_ONLY)" = "0" ] || exit 50
  [ "$(printf '%s\n' "$pr_reo" | kv RISK_ACCEPTABLE)" = "1" ] || exit 51
  [ "$(printf '%s\n' "$pr_reo" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 52
  [ "$(printf '%s\n' "$pr_reo" | kv CYCLES_STARTED)" = "1" ] || exit 53
  rfp_pr=$(printf '%s\n' "$pr_reo" | kv RISK_FP)
  ar_pr=$(bash "$ST" accept-risk "$rfp_pr" --all --base main --reason "user accepted reopened P2 after rebase") || exit 54
  [ "$(printf '%s\n' "$ar_pr" | kv NEXT_ACTION)" = "converged" ] || exit 55
  mc_pr=$(bash "$ST" mark-converged --post-rebase --base main) || exit 56
  [ "$(printf '%s\n' "$mc_pr" | kv CYCLES_COMPLETED)" = "1" ] || exit 57

  # 15c. Cross-cycle hard cap (CR_LOOP_MAX_CYCLES=2), idempotent mark-converged, prepare gate & post-rebase dirty P1
  git checkout -q -b feat/s15-max-cycles main
  printf 'mc1\n' >> app.txt && git commit -qam mc1
  bash "$ST" init >/dev/null || exit 58
  # Cycle 1 converges; retrying mark-converged on the SAME converged HEAD/round MUST be idempotent (never double-count!)
  run_r15 initial-full full "$F15_CLEAN" mc1a >/dev/null || exit 59
  run_r15 confirmation-full full "$F15_CLEAN" mc1b >/dev/null || exit 60
  mc_c1=$(bash "$ST" mark-converged --base main) || exit 61
  [ "$(printf '%s\n' "$mc_c1" | kv CYCLES_IN_BRANCH)" = "1/2" ] || exit 62
  mc_c1_rep=$(bash "$ST" mark-converged --base main) || exit 195
  [ "$(printf '%s\n' "$mc_c1_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 196
  [ "$(printf '%s\n' "$mc_c1_rep" | kv CYCLES_STARTED)" = "1" ] || exit 197
  [ "$(printf '%s\n' "$mc_c1_rep" | kv CYCLES_COMPLETED)" = "1" ] || exit 198
  [ "$(printf '%s\n' "$mc_c1_rep" | kv CYCLES_IN_BRANCH)" = "1/2" ] || exit 199
  # New commit starts Cycle 2 -> allowed
  printf 'mc2\n' >> app.txt && git commit -qam mc2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 63
  run_r15 initial-full full "$F15_CLEAN" mc2a >/dev/null || exit 64
  run_r15 confirmation-full full "$F15_CLEAN" mc2b >/dev/null || exit 65
  mc_c2=$(bash "$ST" mark-converged --base main) || exit 66
  [ "$(printf '%s\n' "$mc_c2" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 67
  # Converged HEAD still reports PURPOSE=converged and diagnose MAX_CYCLES_REACHED=0
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "converged" ] || exit 68
  [ "$(bash "$ST" diagnose --base main | kv MAX_CYCLES_REACHED)" = "0" ] || exit 69
  # Even with clean_streak=2 still on converged HEAD, ordinary prepare MUST fail closed at 2/2 (cannot admit a 3rd cycle!)
  if bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1; then exit 188; fi
  # Step 8.0 post-rebase-confirmation IS allowed after Cycle 2 converged; if it finishes dirty P1,
  # finish emits STOP_REQUIRED=1 + max-cycles-reached, and fixing + returning to Step 3 MUST NOT sneak into incremental!
  git checkout -q main
  printf 'main_s15c\n' > main_s15c.txt && git add main_s15c.txt && git commit -qm main_s15c
  git checkout -q feat/s15-max-cycles
  git rebase -q main || exit 189
  pr_p1=$(run_r15 post-rebase-confirmation full "$F15_P1_P2" mc2pr) || exit 190
  [ "$(printf '%s\n' "$pr_p1" | kv STOP_REQUIRED)" = "1" ] || exit 191
  [ "$(printf '%s\n' "$pr_p1" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 192
  [ "$(printf '%s\n' "$pr_p1" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 193
  printf 'mc3\n' >> app.txt && git commit -qam mc3
  nx_mc3=$(bash "$ST" next --base main) || exit 70
  [ "$(printf '%s\n' "$nx_mc3" | kv PURPOSE)" = "stop" ] || exit 71
  [ "$(printf '%s\n' "$nx_mc3" | kv STOP_REQUIRED)" = "1" ] || exit 72
  [ "$(printf '%s\n' "$nx_mc3" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 73
  [ "$(printf '%s\n' "$nx_mc3" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 74
  if printf '%s\n' "$nx_mc3" | grep -qi 'downgrade tier'; then exit 194; fi
  dg_mc3=$(bash "$ST" diagnose --base main) || exit 75
  [ "$(printf '%s\n' "$dg_mc3" | kv MAX_CYCLES_REACHED)" = "1" ] || exit 76
  [ "$(printf '%s\n' "$dg_mc3" | kv DIAGNOSIS)" = "max-cycles-reached" ] || exit 77
  [ "$(printf '%s\n' "$dg_mc3" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 78
  printf '%s\n' "$dg_mc3" | kv RECOMMENDED_EXITS | grep -q 'split-pr' || exit 79
  printf '%s\n' "$dg_mc3" | kv RECOMMENDED_EXITS | grep -q 'human-takeover' || exit 81
  if printf '%s\n' "$dg_mc3" | kv RECOMMENDED_EXITS | grep -q 'downgrade-tier-and-close'; then exit 80; fi
  # Direct prepare MUST fail closed when MAX_CYCLES=2 is exhausted (zero new round created!)
  sdir_mc3=$(bash "$ST" paths | kv STATE_DIR)
  rcnt_before=$(ls -1 "$sdir_mc3/rounds" | wc -l | tr -d ' ')
  if bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1; then exit 83; fi
  rcnt_after=$(ls -1 "$sdir_mc3/rounds" | wc -l | tr -d ' ')
  [ "$rcnt_before" = "$rcnt_after" ] || exit 84
  # CR_LOOP_MAX_CYCLES=0 disables cross-cycle cap. finish keeps the cap that prepare recorded. A round without
  # recorded policy still takes the live CR_LOOP_MAX_CYCLES=2 and emits STOP_REQUIRED=1 + max-cycles-reached (even on clean!)
  [ "$(CR_LOOP_MAX_CYCLES=0 bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 82
  po_mc3=$(CR_LOOP_MAX_CYCLES=0 bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER") || exit 85
  rd_mc3=$(printf '%s\n' "$po_mc3" | kv ROUND_DIR)
  bash "$ST" claim-slot "$rd_mc3" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 200
  bash "$ST" record-dispatch "$rd_mc3" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t15-mc3" --child-thread-id "ct15-mc3" >/dev/null || exit 201
  bash "$ST" record-result "$rd_mc3" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t15-mc3" --input "$F15_CLEAN" >/dev/null || exit 202
  cp -Rp "$sdir_mc3" "$TMP/mc3-state" || exit 234
  fin_mc3=$(bash "$ST" finish "$rd_mc3" --merged "$F15_CLEAN") || exit 235
  [ "$(printf '%s\n' "$fin_mc3" | kv STOP_REQUIRED)" = "0" ] || exit 236
  [ "$(printf '%s\n' "$fin_mc3" | kv CYCLES_IN_BRANCH)" = "3/0" ] || exit 237
  rm -rf "$sdir_mc3" && mv "$TMP/mc3-state" "$sdir_mc3" || exit 238
  perl -ni -e 'print unless /^(?:severity_policy|cr_tier|skip_p3|round_cap|max_step_backs|max_rounds|max_class_reopens|max_cycles|risk_prompt_round)=/' "$rd_mc3/meta" || exit 239
  fin_mc3=$(bash "$ST" finish "$rd_mc3" --merged "$F15_CLEAN") || exit 203
  [ "$(printf '%s\n' "$fin_mc3" | kv STOP_REQUIRED)" = "1" ] || exit 204
  [ "$(printf '%s\n' "$fin_mc3" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 205
  [ "$(printf '%s\n' "$fin_mc3" | kv CYCLES_IN_BRANCH)" = "3/2" ] || exit 86
  # Over-budget Cycle 3 MUST NOT be allowed to proceed to confirmation-full or mark-converged even with clean_streak=1/2!
  # And diagnose MUST agree with next/prepare (MAX_CYCLES_REACHED=1, DIAGNOSIS=max-cycles-reached, NOT healthy)!
  [ "$(bash "$ST" next --base main | kv STOP_REASON)" = "max-cycles-reached" ] || exit 206
  dg_mc3_ov=$(bash "$ST" diagnose --base main) || exit 228
  [ "$(printf '%s\n' "$dg_mc3_ov" | kv MAX_CYCLES_REACHED)" = "1" ] || exit 229
  [ "$(printf '%s\n' "$dg_mc3_ov" | kv DIAGNOSIS)" = "max-cycles-reached" ] || exit 230
  if bash "$ST" prepare --purpose confirmation-full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1; then exit 207; fi
  # Abandon Cycle 1 via plain reset, converge Cycle 2 -> clean_streak=2 on same HEAD still blocks ordinary prepare and mark-converged on Cycle 3!
  git checkout -q -b feat/s15-abandoned-c1 main
  printf 'ab1\n' >> app.txt && git commit -qam ab1
  bash "$ST" init >/dev/null || exit 208
  run_r15 initial-full full "$F15_P2" ab1 >/dev/null || exit 209
  bash "$ST" reset >/dev/null || exit 210
  run_r15 initial-full full "$F15_CLEAN" ab2a >/dev/null || exit 211
  run_r15 confirmation-full full "$F15_CLEAN" ab2b >/dev/null || exit 212
  bash "$ST" mark-converged --base main >/dev/null || exit 213
  if bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1; then exit 214; fi
  CR_LOOP_MAX_CYCLES=0 run_r15 initial-full full "$F15_CLEAN" ab3a >/dev/null || exit 215
  CR_LOOP_MAX_CYCLES=0 run_r15 confirmation-full full "$F15_CLEAN" ab3b >/dev/null || exit 216
  if bash "$ST" mark-converged --base main >/dev/null 2>&1; then exit 217; fi

  # 15d. Breaker restart via plain reset preserves cycle history; Cycle 2 breaker escalates to max-cycles-reached; --ack-split-or-redesign gate
  git checkout -q -b feat/s15-reset-cycles main
  printf 'rs1\n' >> app.txt && git commit -qam rs1
  bash "$ST" init >/dev/null || exit 87
  CR_LOOP_MAX_ROUNDS=2 CR_LOOP_ROUND_CAP=10 run_r15 initial-full full "$F15_P2" rs1a >/dev/null || exit 88
  h_rs1=$(git rev-parse HEAD)
  printf 'rs2\n' >> app.txt && git commit -qam rs2
  out_rs_c1=$(CR_LOOP_MAX_ROUNDS=2 CR_LOOP_ROUND_CAP=10 run_r15 incremental incremental "$F15_P2" rs1b "$h_rs1") || exit 89
  [ "$(printf '%s\n' "$out_rs_c1" | kv STOP_REQUIRED)" = "1" ] || exit 90
  [ "$(printf '%s\n' "$out_rs_c1" | kv STOP_REASON)" = "max-rounds-reached" ] || exit 91
  [ "$(printf '%s\n' "$out_rs_c1" | kv CYCLES_IN_BRANCH)" = "1/2" ] || exit 92
  # Plain reset preserves cycles_started=1 (does not silently erase history)
  rst1=$(bash "$ST" reset) || exit 93
  [ "$(printf '%s\n' "$rst1" | kv CYCLE_HISTORY_PRESERVED)" = "1" ] || exit 94
  [ "$(printf '%s\n' "$rst1" | kv CYCLES_STARTED)" = "1" ] || exit 95
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 96
  # Cycle 2 starts and hits max-rounds -> escalates to max-cycles-reached in finish, next, and diagnose!
  CR_LOOP_MAX_ROUNDS=2 CR_LOOP_ROUND_CAP=10 run_r15 initial-full full "$F15_P2" rs2a >/dev/null || exit 97
  h_rs2=$(git rev-parse HEAD)
  printf 'rs3\n' >> app.txt && git commit -qam rs3
  out_rs_c2=$(CR_LOOP_MAX_ROUNDS=2 CR_LOOP_ROUND_CAP=10 run_r15 incremental incremental "$F15_P2" rs2b "$h_rs2") || exit 98
  [ "$(printf '%s\n' "$out_rs_c2" | kv STOP_REQUIRED)" = "1" ] || exit 99
  [ "$(printf '%s\n' "$out_rs_c2" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 100
  [ "$(printf '%s\n' "$out_rs_c2" | kv UNDERLYING_STOP_REASON)" = "max-rounds-reached" ] || exit 101
  [ "$(printf '%s\n' "$out_rs_c2" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 102
  nx_rs_c2=$(CR_LOOP_MAX_ROUNDS=2 CR_LOOP_ROUND_CAP=10 bash "$ST" next --base main) || exit 103
  [ "$(printf '%s\n' "$nx_rs_c2" | kv PURPOSE)" = "stop" ] || exit 104
  [ "$(printf '%s\n' "$nx_rs_c2" | kv STOP_REQUIRED)" = "1" ] || exit 105
  [ "$(printf '%s\n' "$nx_rs_c2" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 106
  [ "$(printf '%s\n' "$nx_rs_c2" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 107
  dg_rs_c2=$(CR_LOOP_MAX_ROUNDS=2 CR_LOOP_ROUND_CAP=10 bash "$ST" diagnose --base main) || exit 108
  [ "$(printf '%s\n' "$dg_rs_c2" | kv MAX_CYCLES_REACHED)" = "1" ] || exit 109
  [ "$(printf '%s\n' "$dg_rs_c2" | kv DIAGNOSIS)" = "max-cycles-reached" ] || exit 110
  printf '%s\n' "$dg_rs_c2" | kv RECOMMENDED_EXITS | grep -q 'accept-risk-4r' || exit 111
  # Plain reset after Cycle 2 STILL cannot bypass MAX_CYCLES=2!
  rst2=$(bash "$ST" reset) || exit 112
  [ "$(printf '%s\n' "$rst2" | kv CYCLES_STARTED)" = "2" ] || exit 113
  nx_after_rst2=$(bash "$ST" next --base main) || exit 114
  [ "$(printf '%s\n' "$nx_after_rst2" | kv PURPOSE)" = "stop" ] || exit 115
  [ "$(printf '%s\n' "$nx_after_rst2" | kv STOP_REQUIRED)" = "1" ] || exit 116
  [ "$(printf '%s\n' "$nx_after_rst2" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 117
  [ "$(printf '%s\n' "$nx_after_rst2" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 118
  # Fail-closed validation on reset --ack-split-or-redesign
  if bash "$ST" reset --ack-split-or-redesign >/dev/null 2>&1; then exit 119; fi
  if bash "$ST" reset --ack-split-or-redesign --reason "   " >/dev/null 2>&1; then exit 120; fi
  if bash "$ST" reset --reason "missing ack flag" >/dev/null 2>&1; then exit 121; fi
  # Explicit --ack-split-or-redesign with --reason clears cycle counters and writes ledger audit note
  rst_ack=$(bash "$ST" reset --ack-split-or-redesign --reason "Split PR into core API and UI follow-up") || exit 122
  [ "$(printf '%s\n' "$rst_ack" | kv CYCLES_RESET_ACKED)" = "1" ] || exit 123
  [ "$(printf '%s\n' "$rst_ack" | kv PRIOR_CYCLES_STARTED)" = "2" ] || exit 124
  [ "$(printf '%s\n' "$rst_ack" | kv CYCLES_STARTED)" = "0" ] || exit 125
  led_rst=$(bash "$ST" paths | kv LEDGER)
  grep -q 'cycle-budget-reset (--ack-split-or-redesign; prior cycles_started=2, cycles_completed=0' "$led_rst" || exit 126
  grep -q 'Split PR into core API and UI follow-up' "$led_rst" || exit 127
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 128

  # 15e. Config knobs.maxCycles persistence & env override
  CFG15="$TMP/cfg15.json"
  cat > "$CFG15" <<'JSON'
{"version":1,"authorizedProviders":["codex"],"defaultReviewer":{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"medium"},"council":{"effortMode":"per-model","reviewers":[{"providerInstanceId":"codex","model":"gpt-6.2-sol","effortKey":"reasoningEffort","effort":"high"}]},"knobs":{"maxCycles":3}}
JSON
  T3_CR_LOOP_CONFIG="$TMP/u15.json" bash "$ST" config-set --file "$CFG15" >/dev/null || exit 129
  cs15=$(T3_CR_LOOP_CONFIG="$TMP/u15.json" bash "$ST" config-show) || exit 130
  [ "$(printf '%s\n' "$cs15" | kv KNOB_maxCycles)" = "3" ] || exit 131
  in15_cfg=$(T3_CR_LOOP_CONFIG="$TMP/u15.json" bash "$ST" init) || exit 132
  [ "$(printf '%s\n' "$in15_cfg" | kv MAX_CYCLES)" = "3" ] || exit 133
  in15_env=$(CR_LOOP_MAX_CYCLES=1 T3_CR_LOOP_CONFIG="$TMP/u15.json" bash "$ST" init) || exit 134
  [ "$(printf '%s\n' "$in15_env" | kv MAX_CYCLES)" = "1" ] || exit 135

  # 15f. Legacy state upgrade (missing cycles_* keys) recovers completed cycles from ledger & survives plain reset
  git checkout -q -b feat/s15-legacy-upgrade main
  printf 'lg1\n' >> app.txt && git commit -qam lg1
  bash "$ST" init >/dev/null || exit 136
  run_r15 initial-full full "$F15_CLEAN" lg1a >/dev/null || exit 137
  run_r15 confirmation-full full "$F15_CLEAN" lg1b >/dev/null || exit 138
  bash "$ST" mark-converged --base main >/dev/null || exit 139
  printf 'lg2\n' >> app.txt && git commit -qam lg2
  run_r15 initial-full full "$F15_CLEAN" lg2a >/dev/null || exit 140
  run_r15 confirmation-full full "$F15_CLEAN" lg2b >/dev/null || exit 141
  bash "$ST" mark-converged --base main >/dev/null || exit 142
  printf 'lg3\n' >> app.txt && git commit -qam lg3
  # Strip cycles_* keys to simulate pre-upgrade state file
  sf_lg=$(bash "$ST" paths | kv STATE)
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked)=' "$sf_lg" > "$sf_lg.tmp" && mv "$sf_lg.tmp" "$sf_lg"
  nx_lg=$(bash "$ST" next --base main) || exit 143
  [ "$(printf '%s\n' "$nx_lg" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 144
  [ "$(printf '%s\n' "$nx_lg" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 145
  # Plain reset on legacy state preserves recovered 2/2 history!
  rst_lg=$(bash "$ST" reset) || exit 146
  [ "$(printf '%s\n' "$rst_lg" | kv CYCLES_STARTED)" = "2" ] || exit 147
  [ "$(printf '%s\n' "$rst_lg" | kv CYCLES_COMPLETED)" = "2" ] || exit 148
  [ "$(bash "$ST" next --base main | kv STOP_REASON)" = "max-cycles-reached" ] || exit 149
  # Legacy duplicate Converged retries from the SAME round (identical "rounds so far: 2") count as 1 cycle, not 2!
  git checkout -q -b feat/s15-legacy-dup-conv main
  printf 'ld1\n' >> app.txt && git commit -qam ld1
  bash "$ST" init >/dev/null || exit 218
  run_r15 initial-full full "$F15_CLEAN" ld1a >/dev/null || exit 219
  run_r15 confirmation-full full "$F15_CLEAN" ld1b >/dev/null || exit 220
  bash "$ST" mark-converged --base main >/dev/null || exit 221
  led_ld=$(bash "$ST" paths | kv LEDGER)
  sf_ld=$(bash "$ST" paths | kv STATE)
  printf '\n## Converged at deadbeef — 2026-01-01T00:00:00Z (rounds so far: 2, step-backs: 0)\n' >> "$led_ld"
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked)=' "$sf_ld" > "$sf_ld.tmp" && mv "$sf_ld.tmp" "$sf_ld"
  printf 'ld2\n' >> app.txt && git commit -qam ld2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 222
  rst_ld=$(bash "$ST" reset) || exit 223
  [ "$(printf '%s\n' "$rst_ld" | kv CYCLES_COMPLETED)" = "1" ] || exit 224
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 225

  # 15g. cmd_reset preserves routine_review / routine_escalated and allows first init --routine after --ack-split-or-redesign
  git checkout -q -b feat/s15-routine-reset main
  printf 'rt1\n' >> app.txt && git commit -qam rt1
  bash "$ST" init --routine --tier standard >/dev/null || exit 150
  run_r15 initial-full full "$F15_P2" rt1 >/dev/null || exit 151
  bash "$ST" reset >/dev/null || exit 152
  in_rt_after=$(bash "$ST" init --routine --tier standard) || exit 153
  [ "$(printf '%s\n' "$in_rt_after" | kv ROUTINE_REVIEW)" = "1" ] || exit 154
  # Escalate to high-risk -> plain reset MUST preserve routine_escalated=1 and block downgrade!
  bash "$ST" init --tier high-risk >/dev/null || exit 155
  bash "$ST" reset >/dev/null || exit 156
  if bash "$ST" init --tier standard >/dev/null 2>&1; then exit 157; fi
  if bash "$ST" init --routine --tier standard >/dev/null 2>&1; then exit 158; fi
  # Explicit --ack-split-or-redesign allows fresh first init --routine (even after an intervening plain reset!), while a strict init closes that window!
  bash "$ST" reset --ack-split-or-redesign --reason "Split PR into fresh routine slice" >/dev/null || exit 159
  bash "$ST" reset >/dev/null || exit 226
  in_rt_ack=$(bash "$ST" init --routine --tier standard) || exit 160
  [ "$(printf '%s\n' "$in_rt_ack" | kv ROUTINE_REVIEW)" = "1" ] || exit 161
  bash "$ST" reset --ack-split-or-redesign --reason "Second split for strict review" >/dev/null || exit 162
  bash "$ST" init --tier standard >/dev/null || exit 163
  bash "$ST" reset >/dev/null || exit 227
  if bash "$ST" init --routine --tier standard >/dev/null 2>&1; then exit 164; fi

  # 15h. Interrupted reset (.reset-staged exists while STATE_DIR absent) fails closed in diagnose/verify-final-gate and auto-recovers!
  sdir_rt=$(bash "$ST" paths | kv STATE_DIR)
  run_r15 initial-full full "$F15_P2" rt2 >/dev/null || exit 165
  bash "$ST" reset >/dev/null || exit 166
  # Simulate crash right after archiving old STATE_DIR and before moving .reset-staged into place
  mv "$sdir_rt" "$sdir_rt.reset-staged" || exit 167
  dg_rec=$(bash "$ST" diagnose --base main) || exit 168
  [ "$(printf '%s\n' "$dg_rec" | kv STATE_STATUS)" = "pending-tx-recovery-needed" ] || exit 169
  if bash "$ST" verify-final-gate --base main >/dev/null 2>&1; then exit 170; fi
  in_rec=$(bash "$ST" init) || exit 171
  [ "$(printf '%s\n' "$in_rec" | kv CYCLES_STARTED)" = "1" ] || exit 172
  [ ! -e "$sdir_rt.reset-staged" ] || exit 173

  # 15i. diagnose preserves p1-downgrade-appeal-4r when Cycle 2 stops at rounds_in_cycle>=3 with P0=0, P1>0
  git checkout -q -b feat/s15-p1-appeal-max-cycles main
  printf 'pa1\n' >> app.txt && git commit -qam pa1
  bash "$ST" init >/dev/null || exit 174
  run_r15 initial-full full "$F15_CLEAN" pa1a >/dev/null || exit 175
  run_r15 confirmation-full full "$F15_CLEAN" pa1b >/dev/null || exit 176
  bash "$ST" mark-converged --base main >/dev/null || exit 177
  printf 'pa2\n' >> app.txt && git commit -qam pa2
  CR_LOOP_MAX_ROUNDS=3 CR_LOOP_ROUND_CAP=10 run_r15 initial-full full "$F15_P1_P2" pa2a >/dev/null || exit 178
  h_pa2a=$(git rev-parse HEAD); printf 'pa3\n' >> app.txt && git commit -qam pa3
  CR_LOOP_MAX_ROUNDS=3 CR_LOOP_ROUND_CAP=10 run_r15 incremental incremental "$F15_P1_P2" pa2b "$h_pa2a" >/dev/null || exit 179
  h_pa2b=$(git rev-parse HEAD); printf 'pa4\n' >> app.txt && git commit -qam pa4
  out_pa2c=$(CR_LOOP_MAX_ROUNDS=3 CR_LOOP_ROUND_CAP=10 run_r15 incremental incremental "$F15_P1_P2" pa2c "$h_pa2b") || exit 180
  [ "$(printf '%s\n' "$out_pa2c" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 181
  [ "$(printf '%s\n' "$out_pa2c" | kv P1_APPEAL_ELIGIBLE)" = "1" ] || exit 182
  dg_pa=$(CR_LOOP_MAX_ROUNDS=3 CR_LOOP_ROUND_CAP=10 bash "$ST" diagnose --base main) || exit 183
  [ "$(printf '%s\n' "$dg_pa" | kv MAX_CYCLES_REACHED)" = "1" ] || exit 184
  [ "$(printf '%s\n' "$dg_pa" | kv P1_APPEAL_ELIGIBLE)" = "1" ] || exit 185
  printf '%s\n' "$dg_pa" | kv RECOMMENDED_EXITS | grep -q 'p1-downgrade-appeal-4r' || exit 186

  # 15j. Doc-lint: all 4r routing docs reference RISK_PROMPT_MANDATORY=1 (not stale CONFIRMATION_NEW_P2_ONLY heading)
  grep -q 'RISK_PROMPT_MANDATORY=1' "$PLUGIN_DIR/references/pr-fallback-and-recovery.md" || exit 187
  grep -q 'RISK_PROMPT_MANDATORY=1' "$PLUGIN_DIR/README.md" || exit 231
  grep -q 'POST_REBASE_READY=1' "$PLUGIN_DIR/references/review-protocol.md" || exit 232
  if grep -q 'CONFIRMATION_NEW_P2_ONLY=1` escalation' "$PLUGIN_DIR/README.md"; then exit 233; fi
)
expect "section 16 cross-cycle hard cap (CR_LOOP_MAX_CYCLES), reset history preservation + --ack-split-or-redesign, and high-risk early 4r (RISK_PROMPT_ROUND=2)" "0" "$?"

# Section 17: Unified cycle authority, post-rebase resume/idempotency, pending 4r recovery, legacy migration, and routine escalation
(
  export T3_CR_LOOP_CONFIG="$TMP/u17-default.json"
  R16="$TMP/repo16"
  mkdir -p "$R16" && cd "$R16"
  git init -q -b main .
  git config user.email t@t.com && git config user.name T
  printf 'init\n' > app.txt && git add app.txt && git commit -qm init
  F16_CLEAN="$TMP/s16-clean.json"
  F16_P2="$TMP/s16-p2.json"
  F16_P1_P2="$TMP/s16-p1-p2.json"
  cat > "$F16_CLEAN" <<'JSON'
{"summary":"clean","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F16_P2" <<'JSON'
{"summary":"p2","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Minor edge case","location":"app.txt:1","pattern":"edge","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  cat > "$F16_P1_P2" <<'JSON'
{"summary":"p1+p2","verdict":"findings","findings":[{"severity":"P1","reopens":"","title":"Broken contract","location":"app.txt:1","pattern":"p1","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"},{"severity":"P2","reopens":"","title":"Minor edge case","location":"app.txt:1","pattern":"edge","still_wrong":"","instances":["app.txt:1"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  run_r16() {
    _p="$1"; _m="$2"; _f="$3"; _id="$4"; _s="${5:-}"
    if [ -n "$_s" ]; then
      _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main --since "$_s" --slots s1 --owner "$OWNER") || return 1
    else
      _po=$(bash "$ST" prepare --purpose "$_p" --mode "$_m" --base main --slots s1 --owner "$OWNER") || return 1
    fi
    _rd=$(printf '%s\n' "$_po" | kv ROUND_DIR)
    bash "$ST" claim-slot "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || return 1
    bash "$ST" record-dispatch "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t16-$_id" --child-thread-id "ct16-$_id" >/dev/null || return 1
    bash "$ST" record-result "$_rd" --slot s1 --attempt 1 --owner "$OWNER" --task-id "t16-$_id" --input "$_f" >/dev/null || return 1
    bash "$ST" finish "$_rd" --merged "$_f"
  }

  # 16a. Post-rebase resume & unified mark-converged idempotency at 2/2 cap (C1, C3, C4)
  git checkout -q -b feat/s16-pr-resume main
  printf 'prr1\n' >> app.txt && git commit -qam prr1
  bash "$ST" init >/dev/null || exit 1
  run_r16 initial-full full "$F16_CLEAN" prr1a >/dev/null || exit 2
  run_r16 confirmation-full full "$F16_CLEAN" prr1b >/dev/null || exit 3
  bash "$ST" mark-converged --base main >/dev/null || exit 4
  printf 'prr2\n' >> app.txt && git commit -qam prr2
  run_r16 initial-full full "$F16_CLEAN" prr2a >/dev/null || exit 5
  run_r16 confirmation-full full "$F16_CLEAN" prr2b >/dev/null || exit 6
  bash "$ST" mark-converged --base main >/dev/null || exit 7
  git checkout -q main
  printf 'main_s16a\n' > main_s16a.txt && git add main_s16a.txt && git commit -qm main_s16a
  git checkout -q feat/s16-pr-resume
  git rebase -q main || exit 8
  run_r16 post-rebase-confirmation full "$F16_CLEAN" prr_c >/dev/null || exit 9
  nx_prr=$(bash "$ST" next --base main) || exit 10
  [ "$(printf '%s\n' "$nx_prr" | kv PURPOSE)" = "converged" ] || exit 11
  [ "$(printf '%s\n' "$nx_prr" | kv CONVERGENCE_RECORDED)" = "0" ] || exit 12
  [ "$(printf '%s\n' "$nx_prr" | kv POST_REBASE_READY)" = "1" ] || exit 13
  [ "$(bash "$ST" diagnose --base main | kv MAX_CYCLES_REACHED)" = "0" ] || exit 14
  if bash "$ST" mark-converged --base main >/dev/null 2>&1; then exit 15; fi
  bash "$ST" mark-converged --post-rebase --base main >/dev/null || exit 16
  mc_pr_rep=$(bash "$ST" mark-converged --post-rebase --base main) || exit 17
  [ "$(printf '%s\n' "$mc_pr_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 18
  [ "$(printf '%s\n' "$mc_pr_rep" | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 19
  mc_pl_rep=$(bash "$ST" mark-converged --base main) || exit 20
  [ "$(printf '%s\n' "$mc_pl_rep" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 21
  [ "$(printf '%s\n' "$mc_pl_rep" | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 22
  [ "$(printf '%s\n' "$mc_pl_rep" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 23
  [ "$(bash "$ST" next --base main | kv POST_REBASE_CONFIRMED)" = "1" ] || exit 24

  # Abandoned Cycle 1 + Converged Cycle 2 -> dirty P2-only post-rebase-confirmation emits BOTH RISK_PROMPT_MANDATORY=1 & STOP_REQUIRED=1
  git checkout -q -b feat/s16-pr-p2-cap main
  printf 'prp1\n' >> app.txt && git commit -qam prp1
  bash "$ST" init >/dev/null || exit 25
  run_r16 initial-full full "$F16_P2" prp1a >/dev/null || exit 26
  bash "$ST" reset >/dev/null || exit 27
  run_r16 initial-full full "$F16_CLEAN" prp2a >/dev/null || exit 28
  run_r16 confirmation-full full "$F16_CLEAN" prp2b >/dev/null || exit 29
  bash "$ST" mark-converged --base main >/dev/null || exit 30
  git checkout -q main
  printf 'main_s16a2\n' > main_s16a2.txt && git add main_s16a2.txt && git commit -qm main_s16a2
  git checkout -q feat/s16-pr-p2-cap
  git rebase -q main || exit 31
  out_prp=$(run_r16 post-rebase-confirmation full "$F16_P2" prp_d) || exit 32
  [ "$(printf '%s\n' "$out_prp" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 33
  [ "$(printf '%s\n' "$out_prp" | kv STOP_REQUIRED)" = "1" ] || exit 34
  [ "$(printf '%s\n' "$out_prp" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 35
  nx_prp=$(bash "$ST" next --base main) || exit 36
  [ "$(printf '%s\n' "$nx_prp" | kv PURPOSE)" = "stop" ] || exit 37
  [ "$(printf '%s\n' "$nx_prp" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 38
  rfp_prp=$(printf '%s\n' "$nx_prp" | kv RISK_FP)
  [ -n "$rfp_prp" ] || exit 39
  acc_prp=$(bash "$ST" accept-risk "$rfp_prp" --all --base main --reason "用户确认接受 post-rebase 边缘 P2") || exit 40
  [ "$(printf '%s\n' "$acc_prp" | kv NEXT_ACTION)" = "converged" ] || exit 41
  nx_prp2=$(bash "$ST" next --base main) || exit 42
  [ "$(printf '%s\n' "$nx_prp2" | kv POST_REBASE_READY)" = "1" ] || exit 43
  if bash "$ST" mark-converged --base main >/dev/null 2>&1; then exit 44; fi
  bash "$ST" mark-converged --post-rebase --base main >/dev/null || exit 45
  mc_prp_pl=$(bash "$ST" mark-converged --base main) || exit 46
  [ "$(printf '%s\n' "$mc_prp_pl" | kv IDEMPOTENT_REPLAY)" = "1" ] || exit 47
  [ "$(printf '%s\n' "$mc_prp_pl" | kv CYCLES_COMPLETED)" = "1" ] || exit 48

  # 16b. next surfaces pending RISK_PROMPT_MANDATORY=1 on untouched high-risk R2 HEAD and clears on commit (C2)
  git checkout -q -b feat/s16-next-4r main
  printf 'n4r1\n' >> app.txt && git commit -qam n4r1
  bash "$ST" init --tier high-risk >/dev/null || exit 49
  run_r16 initial-full full "$F16_P2" n4r1 >/dev/null || exit 50
  h_n4r1=$(git rev-parse HEAD); printf 'n4r2\n' >> app.txt && git commit -qam n4r2
  run_r16 incremental incremental "$F16_P2" n4r2 "$h_n4r1" >/dev/null || exit 51
  nx_n4r=$(bash "$ST" next --base main) || exit 52
  [ "$(printf '%s\n' "$nx_n4r" | kv PURPOSE)" = "full" ] || exit 53
  [ "$(printf '%s\n' "$nx_n4r" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 54
  [ -n "$(printf '%s\n' "$nx_n4r" | kv RISK_FP)" ] || exit 55
  printf 'n4r3\n' >> app.txt && git commit -qam n4r3
  nx_n4r_moved=$(bash "$ST" next --base main) || exit 56
  [ "$(printf '%s\n' "$nx_n4r_moved" | kv PURPOSE)" = "incremental" ] || exit 57
  [ -z "$(printf '%s\n' "$nx_n4r_moved" | kv RISK_PROMPT_MANDATORY)" ] || exit 58

  # 16c. Legacy upgrade: baseline post-rebase-confirmation ric=1 NOT counted as Cycle 2; legacy archived reset IS counted (C5)
  git checkout -q -b feat/s16-legacy-pr main
  printf 'lpr1\n' >> app.txt && git commit -qam lpr1
  bash "$ST" init >/dev/null || exit 59
  run_r16 initial-full full "$F16_CLEAN" lpr1a >/dev/null || exit 60
  run_r16 confirmation-full full "$F16_CLEAN" lpr1b >/dev/null || exit 61
  bash "$ST" mark-converged --base main >/dev/null || exit 62
  git checkout -q main
  printf 'main_s16c\n' > main_s16c.txt && git add main_s16c.txt && git commit -qm main_s16c
  git checkout -q feat/s16-legacy-pr
  git rebase -q main || exit 63
  run_r16 post-rebase-confirmation full "$F16_P1_P2" lpr_pr >/dev/null || exit 64
  sf_lpr=$(bash "$ST" paths | kv STATE)
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked|cycle_open|rounds_in_cycle)=' "$sf_lpr" > "$sf_lpr.tmp" && mv "$sf_lpr.tmp" "$sf_lpr"
  printf 'rounds_in_cycle=1\n' >> "$sf_lpr"
  printf 'lpr2\n' >> app.txt && git commit -qam lpr2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 65
  grep -q '^cycles_started=1$' "$sf_lpr" || exit 66
  grep -q '^cycles_completed=1$' "$sf_lpr" || exit 67
  grep -q '^rounds_in_cycle=0$' "$sf_lpr" || exit 68
  rst_lpr=$(bash "$ST" reset) || exit 69
  [ "$(printf '%s\n' "$rst_lpr" | kv CYCLES_STARTED)" = "1" ] || exit 70
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 71
  git checkout -q -b feat/s16-legacy-arch main
  printf 'la1\n' >> app.txt && git commit -qam la1
  bash "$ST" init >/dev/null || exit 72
  run_r16 initial-full full "$F16_CLEAN" la1a >/dev/null || exit 73
  run_r16 confirmation-full full "$F16_CLEAN" la1b >/dev/null || exit 74
  bash "$ST" mark-converged --base main >/dev/null || exit 75
  printf 'la2\n' >> app.txt && git commit -qam la2
  run_r16 initial-full full "$F16_CLEAN" la2a >/dev/null || exit 76
  run_r16 confirmation-full full "$F16_CLEAN" la2b >/dev/null || exit 77
  bash "$ST" mark-converged --base main >/dev/null || exit 78
  sdir_la=$(bash "$ST" paths | kv STATE_DIR)
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked|cycle_open)=' "$sdir_la/state" > "$sdir_la/state.tmp" && mv "$sdir_la/state.tmp" "$sdir_la/state"
  mv "$sdir_la" "$sdir_la.archived-20260101T000000Z" || exit 79
  printf 'la3\n' >> app.txt && git commit -qam la3
  nx_la=$(bash "$ST" next --base main) || exit 80
  [ "$(printf '%s\n' "$nx_la" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 81
  [ "$(printf '%s\n' "$nx_la" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 82

  # 16d. Routine->high-risk same-HEAD confirmation-full does not burn a cycle (at 1/2 and 2/2, C10) + dirty post-rebase keeps dsb=0 (C11)
  git checkout -q -b feat/s16-esc-confirm main
  printf 'ec1\n' >> app.txt && git commit -qam ec1
  bash "$ST" init --routine --tier standard >/dev/null || exit 83
  po_ec1=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER") || exit 84
  rd_ec1=$(printf '%s\n' "$po_ec1" | kv ROUND_DIR)
  bash "$ST" claim-slot "$rd_ec1" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 85
  bash "$ST" record-dispatch "$rd_ec1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_ec1a --child-thread-id ct_ec1a >/dev/null || exit 86
  bash "$ST" record-result "$rd_ec1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_ec1a --input "$F16_CLEAN" >/dev/null || exit 87
  bash "$ST" claim-slot "$rd_ec1" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null || exit 88
  bash "$ST" record-dispatch "$rd_ec1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_ec1b --child-thread-id ct_ec1b >/dev/null || exit 89
  bash "$ST" record-result "$rd_ec1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_ec1b --input "$F16_CLEAN" >/dev/null || exit 90
  bash "$ST" finish "$rd_ec1" --merged "$F16_CLEAN" >/dev/null || exit 91
  bash "$ST" mark-converged --base main >/dev/null || exit 92
  bash "$ST" init --tier high-risk >/dev/null || exit 93
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "confirmation-full" ] || exit 94
  [ "$(bash "$ST" diagnose --base main | kv MAX_CYCLES_REACHED)" = "0" ] || exit 95
  fin_ec2=$(run_r16 confirmation-full full "$F16_CLEAN" ec2) || exit 96
  [ "$(printf '%s\n' "$fin_ec2" | kv CYCLES_STARTED)" = "1" ] || exit 97
  mc_ec2=$(bash "$ST" mark-converged --base main) || exit 98
  [ "$(printf '%s\n' "$mc_ec2" | kv CYCLES_IN_BRANCH)" = "1/2" ] || exit 99
  git checkout -q main
  printf 'main_s16d\n' > main_s16d.txt && git add main_s16d.txt && git commit -qm main_s16d
  git checkout -q feat/s16-esc-confirm
  git rebase -q main || exit 100
  out_c11=$(run_r16 post-rebase-confirmation full "$F16_P1_P2" c11pr) || exit 101
  [ "$(printf '%s\n' "$out_c11" | kv DIRTY_SINCE_STEP_BACK)" = "0/3" ] || exit 102
  printf 'ec2\n' >> app.txt && git commit -qam ec2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 103
  git checkout -q -b feat/s16-esc-cap main
  printf 'ecc1\n' >> app.txt && git commit -qam ecc1
  bash "$ST" init --routine --tier standard >/dev/null || exit 104
  run_r16 initial-full full "$F16_P2" ecc1 >/dev/null || exit 105
  bash "$ST" reset >/dev/null || exit 106
  po_ecc2=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER") || exit 107
  rd_ecc2=$(printf '%s\n' "$po_ecc2" | kv ROUND_DIR)
  bash "$ST" claim-slot "$rd_ecc2" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 108
  bash "$ST" record-dispatch "$rd_ecc2" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_ecc2a --child-thread-id ct_ecc2a >/dev/null || exit 109
  bash "$ST" record-result "$rd_ecc2" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_ecc2a --input "$F16_CLEAN" >/dev/null || exit 110
  bash "$ST" claim-slot "$rd_ecc2" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null || exit 111
  bash "$ST" record-dispatch "$rd_ecc2" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_ecc2b --child-thread-id ct_ecc2b >/dev/null || exit 112
  bash "$ST" record-result "$rd_ecc2" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_ecc2b --input "$F16_CLEAN" >/dev/null || exit 113
  bash "$ST" finish "$rd_ecc2" --merged "$F16_CLEAN" >/dev/null || exit 114
  bash "$ST" mark-converged --base main >/dev/null || exit 115
  bash "$ST" init --tier high-risk >/dev/null || exit 116
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "confirmation-full" ] || exit 117
  [ "$(bash "$ST" diagnose --base main | kv MAX_CYCLES_REACHED)" = "0" ] || exit 118
  if bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1 --owner "$OWNER" >/dev/null 2>&1; then exit 119; fi
  run_r16 confirmation-full full "$F16_CLEAN" ecc2c >/dev/null || exit 120
  mc_ecc=$(bash "$ST" mark-converged --base main) || exit 121
  [ "$(printf '%s\n' "$mc_ecc" | kv CYCLES_IN_BRANCH)" = "2/2" ] || exit 122
  printf 'ecc2\n' >> app.txt && git commit -qam ecc2
  [ "$(bash "$ST" next --base main | kv STOP_REASON)" = "max-cycles-reached" ] || exit 123

  # 16e. C2: next emits pending RISK_PROMPT_MANDATORY=1 on step-back (ROUND_CAP and reopen-triggered) and explicit --purpose post-rebase-confirmation
  git checkout -q -b feat/s16-sb-4r main
  printf 'sb1\n' >> app.txt && git commit -qam sb1
  bash "$ST" init --tier standard >/dev/null || exit 124
  run_r16 initial-full full "$F16_P2" sb1 >/dev/null || exit 125
  h_sb1=$(git rev-parse HEAD); printf 'sb2\n' >> app.txt && git commit -qam sb2
  out_sb2=$(run_r16 incremental incremental "$F16_P2" sb2 "$h_sb1") || exit 126
  [ "$(printf '%s\n' "$out_sb2" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 127
  [ "$(printf '%s\n' "$out_sb2" | kv DIRTY_SINCE_STEP_BACK)" = "2/2" ] || exit 128
  nx_sb2=$(bash "$ST" next --base main) || exit 129
  [ "$(printf '%s\n' "$nx_sb2" | kv PURPOSE)" = "step-back" ] || exit 130
  [ "$(printf '%s\n' "$nx_sb2" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 131
  [ -n "$(printf '%s\n' "$nx_sb2" | kv RISK_FP)" ] || exit 132
  # Explicit --purpose post-rebase-confirmation on untouched HEAD also surfaces pending RISK_PROMPT_MANDATORY=1
  nx_pr_exp=$(bash "$ST" next --base main --purpose post-rebase-confirmation) || exit 133
  [ "$(printf '%s\n' "$nx_pr_exp" | kv PURPOSE)" = "post-rebase-confirmation" ] || exit 134
  [ "$(printf '%s\n' "$nx_pr_exp" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 135
  # Reopen-triggered step-back (dsb < ROUND_CAP, MAX_CLASS_REOPENS=1) also surfaces RISK_PROMPT_MANDATORY=1
  F16_P2_REO="$TMP/s16-p2-reo.json"
  cat > "$F16_P2_REO" <<'JSON'
{"summary":"reopen c1 p2","verdict":"findings","findings":[{"severity":"P2","reopens":"C1","title":"Minor edge case","location":"app.txt:1","pattern":"edge","still_wrong":"still","instances":["app.txt:1"],"fix":"f","prevent":"t"}],"step_back":[],"out_of_scope":[]}
JSON
  git checkout -q -b feat/s16-reo-4r main
  printf 'reo1\n' >> app.txt && git commit -qam reo1
  bash "$ST" init --tier high-risk >/dev/null || exit 136
  run_r16 initial-full full "$F16_P2" reo1 >/dev/null || exit 137
  h_reo1=$(git rev-parse HEAD); printf 'reo2\n' >> app.txt && git commit -qam reo2
  CR_LOOP_MAX_CLASS_REOPENS=1 run_r16 incremental incremental "$F16_P2_REO" reo2 "$h_reo1" >/dev/null || exit 138
  nx_reo=$(CR_LOOP_MAX_CLASS_REOPENS=1 bash "$ST" next --base main) || exit 139
  [ "$(printf '%s\n' "$nx_reo" | kv PURPOSE)" = "step-back" ] || exit 140
  [ "$(printf '%s\n' "$nx_reo" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 141

  # 16f. C5: legacy ledger with routine convergence -> same-HEAD confirmation-full -> strict convergence migrates as 1/2 (not 2/2)
  git checkout -q -b feat/s16-legacy-esc main
  printf 'le1\n' >> app.txt && git commit -qam le1
  bash "$ST" init --routine --tier standard >/dev/null || exit 142
  po_le1=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER") || exit 143
  rd_le1=$(printf '%s\n' "$po_le1" | kv ROUND_DIR)
  bash "$ST" claim-slot "$rd_le1" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 144
  bash "$ST" record-dispatch "$rd_le1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_le1a --child-thread-id ct_le1a >/dev/null || exit 145
  bash "$ST" record-result "$rd_le1" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_le1a --input "$F16_CLEAN" >/dev/null || exit 146
  bash "$ST" claim-slot "$rd_le1" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null || exit 147
  bash "$ST" record-dispatch "$rd_le1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_le1b --child-thread-id ct_le1b >/dev/null || exit 148
  bash "$ST" record-result "$rd_le1" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_le1b --input "$F16_CLEAN" >/dev/null || exit 149
  bash "$ST" finish "$rd_le1" --merged "$F16_CLEAN" >/dev/null || exit 150
  bash "$ST" mark-converged --base main >/dev/null || exit 151
  bash "$ST" init --tier high-risk >/dev/null || exit 152
  run_r16 confirmation-full full "$F16_CLEAN" le2 >/dev/null || exit 153
  bash "$ST" mark-converged --base main >/dev/null || exit 154
  sf_le=$(bash "$ST" paths | kv STATE)
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked|cycle_open)=' "$sf_le" > "$sf_le.tmp" && mv "$sf_le.tmp" "$sf_le"
  printf 'le2\n' >> app.txt && git commit -qam le2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 155
  grep -q '^cycles_completed=1$' "$sf_le" || exit 156
  rst_le=$(bash "$ST" reset) || exit 157
  [ "$(printf '%s\n' "$rst_le" | kv CYCLES_COMPLETED)" = "1" ] || exit 158

  # 16g. C3: over-budget (3/2) ordinary cycle diagnose omits accept-risk-4r & p1-downgrade-appeal-4r (while 2/2 post-rebase keeps accept-risk-4r)
  git checkout -q -b feat/s16-ov-diag main
  printf 'ov1\n' >> app.txt && git commit -qam ov1
  bash "$ST" init >/dev/null || exit 159
  run_r16 initial-full full "$F16_CLEAN" ov1a >/dev/null || exit 160
  run_r16 confirmation-full full "$F16_CLEAN" ov1b >/dev/null || exit 161
  bash "$ST" mark-converged --base main >/dev/null || exit 162
  printf 'ov2\n' >> app.txt && git commit -qam ov2
  run_r16 initial-full full "$F16_CLEAN" ov2a >/dev/null || exit 163
  run_r16 confirmation-full full "$F16_CLEAN" ov2b >/dev/null || exit 164
  bash "$ST" mark-converged --base main >/dev/null || exit 165
  printf 'ov3\n' >> app.txt && git commit -qam ov3
  CR_LOOP_MAX_CYCLES=0 run_r16 initial-full full "$F16_P2" ov3a >/dev/null || exit 166
  dg_ov_p2=$(bash "$ST" diagnose --base main) || exit 167
  [ "$(printf '%s\n' "$dg_ov_p2" | kv MAX_CYCLES_REACHED)" = "1" ] || exit 168
  if printf '%s\n' "$dg_ov_p2" | kv RECOMMENDED_EXITS | grep -q 'accept-risk-4r'; then exit 169; fi
  # Also check 3/2 P1 appeal (ric=3) omits p1-downgrade-appeal-4r
  h_ov3a=$(git rev-parse HEAD); printf 'ov4\n' >> app.txt && git commit -qam ov4
  CR_LOOP_MAX_CYCLES=0 CR_LOOP_ROUND_CAP=10 run_r16 incremental incremental "$F16_P1_P2" ov3b "$h_ov3a" >/dev/null || exit 170
  h_ov3b=$(git rev-parse HEAD); printf 'ov5\n' >> app.txt && git commit -qam ov5
  CR_LOOP_MAX_CYCLES=0 CR_LOOP_ROUND_CAP=10 run_r16 incremental incremental "$F16_P1_P2" ov3c "$h_ov3b" >/dev/null || exit 171
  dg_ov_p1=$(bash "$ST" diagnose --base main) || exit 172
  [ "$(printf '%s\n' "$dg_ov_p1" | kv MAX_CYCLES_REACHED)" = "1" ] || exit 173
  if printf '%s\n' "$dg_ov_p1" | kv RECOMMENDED_EXITS | grep -q 'p1-downgrade-appeal-4r'; then exit 174; fi

  # 16h. C11: legacy dirty post-rebase-confirmation with dirty_since_step_back=1 resets dsb=0 on migration so standard R1 dirty stays within ROUND_CAP=2
  git checkout -q -b feat/s16-legacy-dsb main
  printf 'ldsb1\n' >> app.txt && git commit -qam ldsb1
  bash "$ST" init --tier standard >/dev/null || exit 175
  run_r16 initial-full full "$F16_CLEAN" ldsb1a >/dev/null || exit 176
  run_r16 confirmation-full full "$F16_CLEAN" ldsb1b >/dev/null || exit 177
  bash "$ST" mark-converged --base main >/dev/null || exit 178
  git checkout -q main
  printf 'main_s16h\n' > main_s16h.txt && git add main_s16h.txt && git commit -qm main_s16h
  git checkout -q feat/s16-legacy-dsb
  git rebase -q main || exit 179
  run_r16 post-rebase-confirmation full "$F16_P1_P2" ldsb_pr >/dev/null || exit 180
  sf_ldsb=$(bash "$ST" paths | kv STATE)
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked|cycle_open|rounds_in_cycle|dirty_since_step_back)=' "$sf_ldsb" > "$sf_ldsb.tmp" && mv "$sf_ldsb.tmp" "$sf_ldsb"
  printf 'rounds_in_cycle=1\ndirty_since_step_back=1\n' >> "$sf_ldsb"
  printf 'ldsb2\n' >> app.txt && git commit -qam ldsb2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 181
  grep -q '^dirty_since_step_back=0$' "$sf_ldsb" || exit 182
  out_ldsb_c2=$(run_r16 initial-full full "$F16_P2" ldsb2a) || exit 183
  [ "$(printf '%s\n' "$out_ldsb_c2" | kv DIRTY_SINCE_STEP_BACK)" = "1/2" ] || exit 184
  printf 'ldsb3\n' >> app.txt && git commit -qam ldsb3
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "incremental" ] || exit 185

  # 16i. C2/C3: 2/2 explicit post-rebase next & 4d adjudicate-scope P1->P2 both emit RISK_PROMPT_MANDATORY=1 + STOP_REQUIRED=1; 3/2 explicit next suppresses ordinary 4r
  git checkout -q -b feat/s16-pr-4d-cap main
  printf 'p4d1\n' >> app.txt && git commit -qam p4d1
  bash "$ST" init >/dev/null || exit 186
  run_r16 initial-full full "$F16_CLEAN" p4d1a >/dev/null || exit 187
  run_r16 confirmation-full full "$F16_CLEAN" p4d1b >/dev/null || exit 188
  bash "$ST" mark-converged --base main >/dev/null || exit 189
  printf 'p4d2\n' >> app.txt && git commit -qam p4d2
  run_r16 initial-full full "$F16_CLEAN" p4d2a >/dev/null || exit 190
  run_r16 confirmation-full full "$F16_CLEAN" p4d2b >/dev/null || exit 191
  bash "$ST" mark-converged --base main >/dev/null || exit 192
  git checkout -q main
  printf 'main_s16i\n' > main_s16i.txt && git add main_s16i.txt && git commit -qm main_s16i
  git checkout -q feat/s16-pr-4d-cap
  git rebase -q main || exit 193
  out_p4d=$(run_r16 post-rebase-confirmation full "$F16_P1_P2" p4d_pr) || exit 194
  dfp_p4d=$(printf '%s\n' "$out_p4d" | kv DISPUTE_FP)
  adj_p4d=$(bash "$ST" adjudicate-scope "$dfp_p4d" --classes C1 --decision out-of-scope --user-confirmed \
    --reason "outside threat model" --evidence "app.txt:1" --scope-boundary "local CLI" --base main) || exit 195
  [ "$(printf '%s\n' "$adj_p4d" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 196
  [ "$(printf '%s\n' "$adj_p4d" | kv STOP_REQUIRED)" = "1" ] || exit 197
  [ "$(printf '%s\n' "$adj_p4d" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 198
  [ "$(printf '%s\n' "$adj_p4d" | kv NEXT_ACTION)" = "accept-risk-4r" ] || exit 199
  nx_p4d_exp=$(bash "$ST" next --base main --purpose post-rebase-confirmation) || exit 200
  [ "$(printf '%s\n' "$nx_p4d_exp" | kv RISK_PROMPT_MANDATORY)" = "1" ] || exit 201
  [ "$(printf '%s\n' "$nx_p4d_exp" | kv STOP_REQUIRED)" = "1" ] || exit 202
  [ "$(printf '%s\n' "$nx_p4d_exp" | kv STOP_REASON)" = "max-cycles-reached" ] || exit 203
  # 3/2 over-budget ordinary cycle with pending mandatory 4r: explicit post-rebase next ALSO hides un-convergeable ordinary 4r
  git checkout -q feat/s16-ov-diag
  h_ov3c=$(git rev-parse HEAD); printf 'ov6\n' >> app.txt && git commit -qam ov6
  CR_LOOP_MAX_CYCLES=0 CR_LOOP_ROUND_CAP=10 run_r16 incremental incremental "$F16_P2" ov3d "$h_ov3c" >/dev/null || exit 204
  [ -z "$(bash "$ST" next --base main | kv RISK_PROMPT_MANDATORY)" ] || exit 205
  [ -z "$(bash "$ST" next --base main --purpose post-rebase-confirmation | kv RISK_PROMPT_MANDATORY)" ] || exit 206

  # 16j. C5: legacy routine convergence -> same-HEAD dirty confirmation-full P2 + accept-risk -> strict convergence (+ duplicate retry) migrates as 1/2
  git checkout -q -b feat/s16-legacy-esc-4r main
  printf 'le4r1\n' >> app.txt && git commit -qam le4r1
  bash "$ST" init --routine --tier standard >/dev/null || exit 207
  po_le4r=$(bash "$ST" prepare --purpose initial-full --mode full --base main --slots s1,s2 --owner "$OWNER") || exit 208
  rd_le4r=$(printf '%s\n' "$po_le4r" | kv ROUND_DIR)
  bash "$ST" claim-slot "$rd_le4r" --slot s1 --attempt 1 --owner "$OWNER" --provider codex --model gpt-6.2-sol --options-json '{}' >/dev/null || exit 209
  bash "$ST" record-dispatch "$rd_le4r" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_le4ra --child-thread-id ct_le4ra >/dev/null || exit 210
  bash "$ST" record-result "$rd_le4r" --slot s1 --attempt 1 --owner "$OWNER" --task-id t_le4ra --input "$F16_CLEAN" >/dev/null || exit 211
  bash "$ST" claim-slot "$rd_le4r" --slot s2 --attempt 1 --owner "$OWNER" --provider antigravity --model gemini-4-neon --options-json '{}' >/dev/null || exit 212
  bash "$ST" record-dispatch "$rd_le4r" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_le4rb --child-thread-id ct_le4rb >/dev/null || exit 213
  bash "$ST" record-result "$rd_le4r" --slot s2 --attempt 1 --owner "$OWNER" --task-id t_le4rb --input "$F16_CLEAN" >/dev/null || exit 214
  bash "$ST" finish "$rd_le4r" --merged "$F16_CLEAN" >/dev/null || exit 215
  bash "$ST" mark-converged --base main >/dev/null || exit 216
  bash "$ST" init --tier high-risk >/dev/null || exit 217
  out_le4r_d=$(run_r16 confirmation-full full "$F16_P2" le4r2) || exit 218
  rfp_le4r=$(printf '%s\n' "$out_le4r_d" | kv RISK_FP)
  bash "$ST" accept-risk "$rfp_le4r" --all --base main --reason "user accepted narrow P2 on escalation" >/dev/null || exit 219
  bash "$ST" mark-converged --base main >/dev/null || exit 220
  led_le4r=$(bash "$ST" paths | kv LEDGER)
  sf_le4r=$(bash "$ST" paths | kv STATE)
  # Also append a duplicate legacy strict convergence retry from the same cumulative round (rounds so far: 2)
  sh_le4r=$(git rev-parse --short HEAD)
  printf '\n## Converged at %s — 2026-01-01T00:00:00Z (rounds so far: 2, step-backs: 0)\n' "$sh_le4r" >> "$led_le4r"
  grep -vE '^(cycles_started|cycles_completed|cycle_resets_acked|cycle_open)=' "$sf_le4r" > "$sf_le4r.tmp" && mv "$sf_le4r.tmp" "$sf_le4r"
  printf 'le4r2\n' >> app.txt && git commit -qam le4r2
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "initial-full" ] || exit 221
  grep -q '^cycles_completed=1$' "$sf_le4r" || exit 222

  # 16k. C11: post-rebase-confirmation reopen does NOT count toward next ordinary cycle's MAX_CLASS_REOPENS breaker
  git checkout -q -b feat/s16-pr-reopen main
  printf 'prro1\n' >> app.txt && git commit -qam prro1
  bash "$ST" init --tier high-risk >/dev/null || exit 223
  run_r16 initial-full full "$F16_P2" prro1a >/dev/null || exit 224
  h_prro1=$(git rev-parse HEAD); printf 'prro2\n' >> app.txt && git commit -qam prro2
  run_r16 incremental incremental "$F16_CLEAN" prro1b "$h_prro1" >/dev/null || exit 225
  run_r16 confirmation-full full "$F16_CLEAN" prro1c >/dev/null || exit 226
  bash "$ST" mark-converged --base main >/dev/null || exit 227
  git checkout -q main
  printf 'main_s16k\n' > main_s16k.txt && git add main_s16k.txt && git commit -qm main_s16k
  git checkout -q feat/s16-pr-reopen
  git rebase -q main || exit 228
  run_r16 post-rebase-confirmation full "$F16_P2_REO" prro_pr >/dev/null || exit 229
  printf 'prro3\n' >> app.txt && git commit -qam prro3
  out_prro_c2=$(run_r16 initial-full full "$F16_P2_REO" prro2a) || exit 230
  [ -z "$(printf '%s\n' "$out_prro_c2" | kv REOPEN_BREACHED)" ] || exit 231
  printf 'prro4\n' >> app.txt && git commit -qam prro4
  [ "$(bash "$ST" next --base main | kv PURPOSE)" = "incremental" ] || exit 232
  [ "$(bash "$ST" diagnose --base main | kv TOP_REOPENED_CLASSES)" = "C1(1)" ] || exit 233
)
expect "section 17 unified cycle authority, post-rebase resume/idempotency, pending 4r recovery, legacy migration, and routine escalation" "0" "$?"

bash "$HERE/test-t3-cr-standing.sh"
expect "standing review commands" "0" "$?"

printf '%s passed, %s failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
