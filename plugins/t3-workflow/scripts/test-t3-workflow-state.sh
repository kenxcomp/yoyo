#!/usr/bin/env bash
# test-t3-workflow-state.sh — self-contained regression suite for plugins/t3-workflow (v1.3.0).
# Usage: bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh   (exit 0 = all pass)

set -u
HERE=$(cd "$(dirname "$0")" && pwd -P)
WF_STATE="$HERE/t3-workflow-state.sh"
WF_INSTALL="$HERE/install-skills.sh"
REPO_ROOT=$(cd "$HERE/../../.." && pwd -P)
CR_STATE="$REPO_ROOT/plugins/t3-cr-loop/scripts/t3-cr-state.sh"

TMP=$(mktemp -d "${TMPDIR:-/tmp}/t3-wf-test.XXXXXX") || exit 2
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME"
PASS=0; FAIL=0

ok()     { PASS=$((PASS + 1)); }
bad()    { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$*"; }
expect() { if [ "$2" = "$3" ]; then ok; else bad "$1: expected '$2', got '$3'"; fi; }
kv()     { sed -n "s/^$1=//p" | head -n 1; }

# Setup main repo + two linked worktrees
MAIN="$TMP/repo"
WT1="$TMP/wt1"
WT2="$TMP/wt2"
mkdir -p "$MAIN" && cd "$MAIN" || exit 2
git init -q -b main .
git config user.email test@example.invalid
git config user.name Test
printf 'contract v1\n' > contract.txt
printf 'test v1\n' > test.txt
printf 'impl v0\n' > impl.txt
git add . && git commit -qm base
BASE_SHA=$(git rev-parse main)

git worktree add -q -b feat/task-a "$WT1" main
git worktree add -q -b feat/task-b "$WT2" main

# --- 1. Pure read-only pre-init checks create ZERO files ---
cd "$WT1" || exit 2
p_wt1=$(bash "$WF_STATE" path)
SF1=$(printf '%s\n' "$p_wt1" | kv STATE_FILE)
expect "wt1 path reports EXISTS=0 before init" "0" "$(printf '%s\n' "$p_wt1" | kv EXISTS)"
expect "wt1 show --summary reports STATE_EXISTS=0" "0" "$(bash "$WF_STATE" show --summary | kv STATE_EXISTS)"
bash "$WF_STATE" check-stage-ready --for stage2 >/dev/null 2>&1
expect "check-stage-ready fails when uninitialized" "1" "$?"
[ ! -e "$SF1" ] && [ ! -e "$(dirname "$SF1")/t3-workflow-state.lock" ] && ok || bad "read-only commands created state or lock file!"

# --- 2. Linked worktree isolation + clean tree compatibility with git status & t3-cr-state.sh tree-clean ---
cat > "$TMP/init1.json" <<JSON
{
  "stage": "stage1-planning",
  "taskMeta": {
    "taskTitle": "Task A",
    "targetBranch": "main",
    "baseRef": "main",
    "expectedBaseSha": "$BASE_SHA",
    "hasTrellis": true,
    "workflowTier": "tdd",
    "implementationAuthorized": false,
    "publishAuthorized": true,
    "coordinatorThreadId": "coord-1",
    "taskThreadId": "task-a-1",
    "modelConfig": {
      "HOST": { "providerInstanceId": "antigravity", "model": "gemini-4-neon" },
      "BLUE": { "providerInstanceId": "claudeAgent", "model": "claude-opus-5-5" },
      "RED": { "providerInstanceId": "codex", "model": "gpt-6.2-sol" }
    }
  }
}
JSON
bash "$WF_STATE" init --file "$TMP/init1.json" >/dev/null
expect "wt1 init succeeds" "0" "$?"
bash "$WF_STATE" init --file "$TMP/init1.json" >/dev/null 2>&1
expect "duplicate init without --force fails" "2" "$?"

cd "$WT2" || exit 2
SF2=$(bash "$WF_STATE" path | kv STATE_FILE)
[ "$SF1" != "$SF2" ] && ok || bad "linked worktrees share state file path ($SF1)!"
expect "wt2 remains uninitialized after wt1 init" "0" "$(bash "$WF_STATE" path | kv EXISTS)"
bash "$WF_STATE" init --file "$TMP/init1.json" >/dev/null
expect "wt2 init independent of wt1" "0" "$?"

cd "$WT1" || exit 2
porc=$(git status --porcelain=v1 --untracked-files=all --ignored=traditional --ignore-submodules=none)
expect "wt1 git status remains completely clean after state init" "" "$porc"
if [ -f "$CR_STATE" ]; then
  expect "t3-cr-state.sh tree-clean stays clean with t3-workflow-state.json" "TREE=clean" "$(bash "$CR_STATE" tree-clean | head -n 1)"
fi

# --- 3. Stage 1 -> Stage 2 readiness gate ---
out_s2_fail=$(bash "$WF_STATE" check-stage-ready --for stage2)
expect "stage2 fails while unauthorized and missing planCommitSha" "1:0" "$?:$(printf '%s\n' "$out_s2_fail" | kv READY)"

mkdir -p .trellis/tasks/01-task-a
printf '# PRD\n' > .trellis/tasks/01-task-a/prd.md
git add .trellis && git commit -qm "chore(plan): lock tri-plan for task-a"
PLAN_SHA=$(git rev-parse HEAD)

bash "$WF_STATE" patch --json "{\"taskMeta\":{\"taskDir\":\".trellis/tasks/01-task-a\",\"planCommitSha\":\"$PLAN_SHA\",\"implementationAuthorized\":true}}" >/dev/null
expect "patch planCommitSha & authorization succeeds" "0" "$?"
out_s2_ok=$(bash "$WF_STATE" check-stage-ready --for stage2)
expect "stage2 passes after clean plan commit & auth" "0:1" "$?:$(printf '%s\n' "$out_s2_ok" | kv READY)"

# Dirty tree blocks stage2
printf 'untracked\n' > dirty.tmp
out_s2_dirty=$(bash "$WF_STATE" check-stage-ready --for stage2)
expect "stage2 fails when working tree is dirty" "1:0" "$?:$(printf '%s\n' "$out_s2_dirty" | kv READY)"
rm -f dirty.tmp

# --- 4. Ownership upserts, deduplication, merge-preservation & validation ---
# Pre-dispatch delegate registration by clientRequestId, then partial update adding taskId (must merge & deduplicate!)
out_d1=$(bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step2","generation":1,"clientRequestId":"crid-blue-1","hasWorktree":true,"terminalState":"active","disposition":"active"}')
expect "upsert-delegate pre-dispatch count=1" "0:1" "$?:$(printf '%s\n' "$out_d1" | kv DELEGATE_COUNT)"
out_d1b=$(bash "$WF_STATE" upsert-delegate --json "{\"clientRequestId\":\"crid-blue-1\",\"taskId\":\"tid-blue-1\",\"childThreadId\":\"ct-blue-1\",\"canonicalWorktreePath\":\"/tmp/wt-blue\",\"branch\":\"tmp/blue\",\"headSha\":\"$PLAN_SHA\",\"terminalState\":\"active\",\"disposition\":\"active\"}")
expect "upsert-delegate merges by clientRequestId (count still 1)" "0:1" "$?:$(printf '%s\n' "$out_d1b" | kv DELEGATE_COUNT)"
# Partial terminalState update by taskId ONLY must NOT wipe clientRequestId, childThreadId, or canonicalWorktreePath!
bash "$WF_STATE" upsert-delegate --json '{"taskId":"tid-blue-1","terminalState":"completed","disposition":"integrated"}' >/dev/null
expect "partial update by taskId succeeds" "0" "$?"
d1_json=$(bash "$WF_STATE" show --section ownership)
printf '%s\n' "$d1_json" | grep -q '"clientRequestId" : "crid-blue-1"' && printf '%s\n' "$d1_json" | grep -q '"/tmp/wt-blue"' && ok || bad "partial delegate update wiped identity/worktree fields!"

# Add second delegate (red); conflicting taskId+clientRequestId across two entries MUST fail closed!
bash "$WF_STATE" upsert-delegate --json "{\"role\":\"red\",\"step\":\"step2\",\"generation\":1,\"clientRequestId\":\"crid-red-1\",\"taskId\":\"tid-red-1\",\"hasWorktree\":true,\"canonicalWorktreePath\":\"/tmp/wt-red\",\"branch\":\"tmp/red\",\"headSha\":\"$PLAN_SHA\",\"terminalState\":\"active\",\"disposition\":\"active\"}" >/dev/null
expect "upsert second delegate succeeds" "0" "$?"
bash "$WF_STATE" upsert-delegate --json '{"taskId":"tid-blue-1","clientRequestId":"crid-red-1","terminalState":"completed","disposition":"integrated"}' >/dev/null 2>&1
expect "conflicting taskId & clientRequestId rejected fail-closed" "2" "$?"
bash "$WF_STATE" upsert-delegate --json '{"taskId":"tid-blue-1","role":"red","terminalState":"completed","disposition":"integrated"}' >/dev/null 2>&1
expect "immutable role change rejected fail-closed" "2" "$?"

# Replay slot + simulator keyed by (hostId, udid) + build output
bash "$WF_STATE" upsert-replay --json "{\"owner\":\"host-helper\",\"canonicalWorktreePath\":\"/tmp/wt-replay\",\"branch\":\"tmp/replay\",\"headSha\":\"$PLAN_SHA\",\"disposition\":\"replay-evidence-saved\"}" >/dev/null
expect "upsert-replay succeeds" "0" "$?"
bash "$WF_STATE" upsert-replay --json '{"owner":"not-host","canonicalWorktreePath":"/tmp/x","disposition":"active"}' >/dev/null 2>&1
expect "upsert-replay rejects non-host-helper owner" "2" "$?"
bash "$WF_STATE" upsert-simulator --json '{"udid":"SIM-123","hostId":"local","origin":"session-created","openedInDevicePanel":true,"disposition":"active"}' >/dev/null
expect "upsert-simulator (local, SIM-123) succeeds" "0" "$?"
# Same UDID on a second hostId MUST NOT overwrite local host's simulator!
out_s2h=$(bash "$WF_STATE" upsert-simulator --json '{"udid":"SIM-123","hostId":"ssh-mac-2","origin":"pre-existing","openedInDevicePanel":false,"disposition":"active"}')
expect "upsert-simulator keys by (hostId, udid) -> count=2" "0:2" "$?:$(printf '%s\n' "$out_s2h" | kv SIMULATOR_COUNT)"
# Updating same (hostId, udid) with conflicting origin MUST fail closed!
bash "$WF_STATE" upsert-simulator --json '{"udid":"SIM-123","hostId":"local","origin":"pre-existing","disposition":"closed"}' >/dev/null 2>&1
expect "upsert-simulator rejects origin mutation" "2" "$?"
bash "$WF_STATE" upsert-build-output --json '{"path":"/tmp/dd-1","kind":"derived-data","disposition":"active"}' >/dev/null
expect "upsert-build-output succeeds" "0" "$?"
out=$(bash "$WF_STATE" upsert-build-output --json '{"path":"/tmp/./dd-1","kind":"derived-data","disposition":"active","class":"cache"}')
expect "upsert-build-output merges another spelling of the path" "BUILD_OUTPUT_COUNT=1 BUILD_OUTPUT_RESULT=updated" "$(printf '%s' "$out" | tr '\n' ' ')"
out=$(bash "$WF_STATE" upsert-build-output --json '{"path":"/tmp/dd-1","kind":"derived-data","disposition":"active"}')
expect "upsert-build-output keeps omitted keys" "BUILD_OUTPUT_RESULT=unchanged" "$(printf '%s\n' "$out" | tail -1)"
bash "$WF_STATE" upsert-build-output --json '{"path":"/tmp/dd-1","kind":"derived-data","disposition":"active","source":"hook"}' >/dev/null 2>&1
expect "upsert-build-output refuses a given source" "2" "$?"
bash "$WF_STATE" upsert-build-output --json '{"path":"/tmp/dd-1","kind":"other","disposition":"active"}' --expect-created-at other --expect-build-root-id none >/dev/null 2>&1
expect "upsert-build-output refuses another state" "2" "$?"
bash "$WF_STATE" ensure-build-root-id --expect-created-at other --expect-build-root-id none >/dev/null 2>&1
expect "ensure-build-root-id refuses another state" "2" "$?"

# Explicit empty terminalState / disposition on existing delegate MUST fail closed (exit 2), NOT silently preserve old value!
bash "$WF_STATE" upsert-delegate --json '{"taskId":"tid-blue-1","terminalState":""}' >/dev/null 2>&1
expect "explicit empty terminalState rejected fail-closed" "2" "$?"
bash "$WF_STATE" upsert-delegate --json '{"taskId":"tid-blue-1","disposition":""}' >/dev/null 2>&1
expect "explicit empty disposition rejected fail-closed" "2" "$?"

# Strict typed JSON checks: duplicate keys, numeric string forgery (taskTitle: 42), non-finite 1e999, and direct planCalibration patch MUST fail closed!
bash "$WF_STATE" patch --json '{"stage":"stage2-implementing","stage":"stage3-cr-pr"}' >/dev/null 2>&1
expect "duplicate JSON key rejected" "2" "$?"
bash "$WF_STATE" patch --json '{"taskMeta":{"taskTitle":42}}' >/dev/null 2>&1
expect "number masquerading as string (taskTitle: 42) rejected" "2" "$?"
bash "$WF_STATE" patch --json '{"taskMeta":{"modelConfig":{"HOST":{"x":1e999}}}}' >/dev/null 2>&1
expect "non-finite JSON number (1e999) rejected fail-closed" "2" "$?"
bash "$WF_STATE" patch --json '{"planCalibration":{"status":"passed"}}' >/dev/null 2>&1
expect "patch cannot forge planCalibration" "2" "$?"
bash "$WF_STATE" patch --json '{"stage":"stage2-calibrated"}' >/dev/null 2>&1
expect "patch cannot forge stage2-calibrated" "2" "$?"

# Non-canonical repo-relative paths rejected fail-closed by compute-red-tree
bash "$WF_STATE" compute-red-tree --paths "./contract.txt" >/dev/null 2>&1
expect "compute-red-tree rejects non-canonical ./ path" "2" "$?"
bash "$WF_STATE" compute-red-tree --paths "sub/../contract.txt" >/dev/null 2>&1
expect "compute-red-tree rejects .. traversal path" "2" "$?"

# --- 5. Deterministic compute-red-tree (exact bytes, UTF-8/Chinese, leading/trailing spaces, NUL-file newlines, literal pathspecs) ---
rt1=$(bash "$WF_STATE" compute-red-tree --paths "contract.txt,test.txt")
RT1_HASH=$(printf '%s\n' "$rt1" | kv RED_INPUT_TREE)
expect "compute-red-tree produces v1 hash and 0 missing" "2:0" "$(printf '%s\n' "$rt1" | kv PATH_COUNT):$(printf '%s\n' "$rt1" | kv MISSING_COUNT)"

# Test Chinese filename + leading/trailing space filename + NUL-delimited path with newline!
printf 'cn\n' > "中文用例.txt"
printf 'sp\n' > " lead-space.txt "
git add "中文用例.txt" " lead-space.txt " && git commit -qm "test: unicode and space paths"
printf '%s\0%s\0' "中文用例.txt" " lead-space.txt " > "$TMP/null-paths.bin"
rt_uni=$(bash "$WF_STATE" compute-red-tree --paths-null-file "$TMP/null-paths.bin")
expect "compute-red-tree handles UTF-8 Chinese & leading/trailing space paths cleanly" "0:2:0" \
  "$?:$(printf '%s\n' "$rt_uni" | kv PATH_COUNT):$(printf '%s\n' "$rt_uni" | kv MISSING_COUNT)"
# Leading-space path must NOT collide with trimmed path!
rt_trim=$(bash "$WF_STATE" compute-red-tree --paths "lead-space.txt")
expect "trimmed path does not collide with leading/trailing space file (MISSING_COUNT=1)" "0:1" "$?:$(printf '%s\n' "$rt_trim" | kv MISSING_COUNT)"

printf 'impl v1\n' > impl.txt
git commit -qam "feat: implement task-a"
IMPL_SHA=$(git rev-parse HEAD)
RT1_SAME=$(bash "$WF_STATE" compute-red-tree --paths "contract.txt,test.txt" | kv RED_INPUT_TREE)
expect "unrelated impl change keeps RED_INPUT_TREE identical" "$RT1_HASH" "$RT1_SAME"

bash "$WF_STATE" patch --json "{\"stage\":\"stage2-implementing\",\"mergeState\":{\"contractSha\":\"$PLAN_SHA\",\"postRedHead\":\"$PLAN_SHA\",\"postRedHeadStatus\":\"valid\",\"postBlueHead\":\"$IMPL_SHA\",\"postBlueHeadStatus\":\"valid\",\"lastVerifiedStage\":\"green-verified\",\"lastRedInputTree\":\"$RT1_HASH\",\"lastRedInputPaths\":[\"contract.txt\",\"test.txt\"],\"activeMergeIntent\":{\"step\":\"apply-blue\",\"preHead\":\"$PLAN_SHA\",\"sourceSha\":\"$IMPL_SHA\",\"expectedTreeHash\":\"abc\",\"patchHash\":\"def\"}}}" >/dev/null
expect "patch mergeState succeeds" "0" "$?"

# --- 6. Plan Calibration Gate & Stage 3 / Cleanup readiness ---
# Reject calibration while activeMergeIntent is open / active delegate remains!
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$IMPL_SHA\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects while activeMergeIntent/active delegate open" "2" "$?"
# Stage 3, cleanup, and reset MUST also fail while activeMergeIntent is open AND red delegate is still active!
out_s3_blk=$(bash "$WF_STATE" check-stage-ready --for stage3)
expect "stage3 blocked by activeMergeIntent + active delegate" "1:0" "$?:$(printf '%s\n' "$out_s3_blk" | kv READY)"
bash "$WF_STATE" check-stage-ready --for cleanup >/dev/null 2>&1
expect "cleanup blocked by activeMergeIntent + active delegate" "1" "$?"
bash "$WF_STATE" reset --confirm >/dev/null 2>&1
expect "reset refuses while activeMergeIntent/delegate open" "2" "$?"

# Clear activeMergeIntent and mark red delegate completed
bash "$WF_STATE" patch --json '{"mergeState":{"activeMergeIntent":null}}' >/dev/null
bash "$WF_STATE" upsert-delegate --json '{"taskId":"tid-red-1","terminalState":"completed","disposition":"integrated"}' >/dev/null

# Reject blank/empty verifiedTests, missing redToGreenEvidence on TDD, mismatched planCommitSha, wrong implementedSha, dirty tree
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$IMPL_SHA\",\"verifiedTests\":[\"\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects blank string in verifiedTests" "2" "$?"
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$IMPL_SHA\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"   \",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects blank redToGreenEvidence on TDD" "2" "$?"
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"planCommitSha\":\"$BASE_SHA\",\"implementedSha\":\"$IMPL_SHA\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects mismatched planCommitSha" "2" "$?"
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$PLAN_SHA\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects mismatched implementedSha" "2" "$?"
printf 'tmp\n' > stray.tmp
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$IMPL_SHA\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects dirty tree" "2" "$?"
rm -f stray.tmp

# Fake nonexistent contractSha (valid 40-hex format but not a real commit) MUST fail record-calibration & stage3!
FAKE_SHA="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
bash "$WF_STATE" patch --json "{\"mergeState\":{\"contractSha\":\"$FAKE_SHA\"}}" >/dev/null
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$IMPL_SHA\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"ok\"}" >/dev/null 2>&1
expect "record-calibration rejects nonexistent contractSha" "2" "$?"
bash "$WF_STATE" patch --json "{\"mergeState\":{\"contractSha\":\"$PLAN_SHA\"}}" >/dev/null

# Record valid calibration
out_cal=$(bash "$WF_STATE" record-calibration --json "{\"status\":\"passed-with-notes\",\"implementedSha\":\"$IMPL_SHA\",\"changedFiles\":[\"impl.txt\"],\"keyContracts\":[\"contract.txt\"],\"verifiedTests\":[\"T1\",\"T2\"],\"redToGreenEvidence\":\"T1/T2 red->green\",\"alignmentSummary\":\"100% aligned with minor helper extraction\",\"minorAdjustments\":[\"extracted helper\"],\"crFocusNotes\":[\"check concurrency\"]}")
expect "record-calibration advances stage to stage2-calibrated" "0:stage2-calibrated" "$?:$(printf '%s\n' "$out_cal" | kv STAGE)"

# Stage 3 & cleanup both READY=1!
out_s3_ok=$(bash "$WF_STATE" check-stage-ready --for stage3)
expect "stage3 passes when calibrated, clean, terminal, and red tree matches" "0:1:0" "$?:$(printf '%s\n' "$out_s3_ok" | kv READY):$(printf '%s\n' "$out_s3_ok" | kv REPLAY_NEEDED)"

# Re-verify stage3 rejects nonexistent contractSha even after calibration passed!
bash "$WF_STATE" patch --json "{\"mergeState\":{\"contractSha\":\"$FAKE_SHA\"}}" >/dev/null
out_s3_fake=$(bash "$WF_STATE" check-stage-ready --for stage3)
expect "stage3 rejects nonexistent contractSha" "1:0" "$?:$(printf '%s\n' "$out_s3_fake" | kv READY)"
bash "$WF_STATE" patch --json "{\"mergeState\":{\"contractSha\":\"$PLAN_SHA\"}}" >/dev/null

out_cl_ok=$(bash "$WF_STATE" check-stage-ready --for cleanup)
expect "cleanup passes and reports full restored counts (2 sims across 2 hosts!)" "0:1:2:1:2:1" \
  "$?:$(printf '%s\n' "$out_cl_ok" | kv READY):$(printf '%s\n' "$out_cl_ok" | kv DELEGATE_COUNT):$(printf '%s\n' "$out_cl_ok" | kv REPLAY_SLOT_COUNT):$(printf '%s\n' "$out_cl_ok" | kv SIMULATOR_COUNT):$(printf '%s\n' "$out_cl_ok" | kv BUILD_OUTPUT_COUNT)"

# Modifying test.txt moves HEAD & changes RED_INPUT_TREE -> record-calibration MUST reject stale lastRedInputTree on TDD!
printf 'test v2\n' > test.txt
git commit -qam "test: tweak assertion"
NEW_HEAD=$(git rev-parse HEAD)
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$NEW_HEAD\",\"verifiedTests\":[\"T1\",\"T2\"],\"redToGreenEvidence\":\"T1/T2\",\"alignmentSummary\":\"recalibrated\"}" >/dev/null 2>&1
expect "TDD record-calibration rejects stale lastRedInputTree before replay" "2" "$?"
out_s3_rep=$(bash "$WF_STATE" check-stage-ready --for stage3)
expect "stage3 detects stale lastRedInputTree (REPLAY_NEEDED=1)" "1:0:1" "$?:$(printf '%s\n' "$out_s3_rep" | kv READY):$(printf '%s\n' "$out_s3_rep" | kv REPLAY_NEEDED)"

# Check-stage-ready exits 2 (not 255!) on branch mismatch!
git checkout -q -b feat/other-branch
bash "$WF_STATE" check-stage-ready --for stage3 >/dev/null 2>&1
expect "check-stage-ready exits 2 on branch mismatch" "2" "$?"
bash "$WF_STATE" show --summary >/dev/null 2>&1
expect "show fails closed with exit 2 on branch mismatch" "2" "$?"
expect "show --allow-branch-mismatch reads stored branch" "feat/task-a" "$(bash "$WF_STATE" show --summary --allow-branch-mismatch | kv TASK_BRANCH)"
git checkout -q feat/task-a

# Default-initialized wt2 (unauthorized, no planCommitSha, no contractSha) MUST NOT pass record-calibration or stage3!
cd "$WT2" || exit 2
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$(git rev-parse HEAD)\",\"verifiedTests\":[\"T1\"],\"redToGreenEvidence\":\"ok\",\"alignmentSummary\":\"fake\"}" >/dev/null 2>&1
expect "wt2 rejects record-calibration while implementationAuthorized=false" "2" "$?"

# --- 7b. Round 3 regressions: stage1 rollback clears calibration, single-track skips stale Red, integer 1.0, check-stage-ready locking, non-ASCII UTF-8 ---
cd "$WT1" || exit 2
# (a) JSON Schema integer 1.0 & scientific 10000000000000000000e-19 accepted & normalized to 1; 1.5 and 0.0 rejected!
bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step4-fix","generation":1.0,"clientRequestId":"crid-int-norm","taskId":"tid-int-norm","hasWorktree":false,"terminalState":"completed","disposition":"integrated"}' >/dev/null
expect "upsert-delegate accepts JSON integer 1.0 (schema parity)" "0" "$?"
bash "$WF_STATE" show --section ownership | grep -q '"generation" : 1,' && ok || bad "generation 1.0 not normalized to canonical integer 1!"
bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step4-fix","generation":10000000000000000000e-19,"clientRequestId":"crid-int-sci","taskId":"tid-int-sci","hasWorktree":false,"terminalState":"completed","disposition":"integrated"}' >/dev/null
expect "upsert-delegate accepts scientific integer 10000000000000000000e-19 == 1" "0" "$?"
bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step4-fix","generation":1e+0000000000,"clientRequestId":"crid-int-zexp","taskId":"tid-int-zexp","hasWorktree":false,"terminalState":"completed","disposition":"integrated"}' >/dev/null
expect "upsert-delegate accepts leading-zero exponent 1e+0000000000 == 1" "0" "$?"
bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step4-fix","generation":0.01e+0000000002,"clientRequestId":"crid-int-zexp2","taskId":"tid-int-zexp2","hasWorktree":false,"terminalState":"completed","disposition":"integrated"}' >/dev/null
expect "upsert-delegate accepts leading-zero exponent 0.01e+0000000002 == 1" "0" "$?"
bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step4-fix","generation":1.5,"clientRequestId":"crid-int-bad","taskId":"tid-int-bad","hasWorktree":false,"terminalState":"completed","disposition":"integrated"}' >/dev/null 2>&1
expect "upsert-delegate rejects non-integer 1.5" "2" "$?"
bash "$WF_STATE" upsert-delegate --json '{"role":"blue","step":"step4-fix","generation":0.0,"clientRequestId":"crid-int-zero","taskId":"tid-int-zero","hasWorktree":false,"terminalState":"completed","disposition":"integrated"}' >/dev/null 2>&1
expect "upsert-delegate rejects zero 0.0" "2" "$?"

# Non-ASCII Chinese path error message in compute-red-tree MUST preserve exact UTF-8 (no mojibake)!
err_cn_path=$(bash "$WF_STATE" compute-red-tree --paths './中文用例.txt' 2>&1); rc_cn_path=$?
expect "compute-red-tree rejects non-canonical ./中文用例.txt" "2" "$rc_cn_path"
printf '%s\n' "$err_cn_path" | grep -q './中文用例.txt' && ok || bad "Chinese path error message mojibake: $err_cn_path"

# (b) Single-track switching with stale lastRedInputPaths/Tree MUST pass stage3!
bash "$WF_STATE" patch --json '{"taskMeta":{"workflowTier":"single-track"},"mergeState":{"lastRedInputTree":"v1:stale0000"}}' >/dev/null
expect "patch switching to single-track with stale Red tree succeeds" "0" "$?"
bash "$WF_STATE" record-calibration --json "{\"status\":\"passed\",\"implementedSha\":\"$(git rev-parse HEAD)\",\"verifiedTests\":[\"T-SINGLE\"],\"alignmentSummary\":\"Single track calibrated\"}" >/dev/null
expect "record-calibration succeeds on single-track despite stale Red hash" "0" "$?"
out_st3=$(bash "$WF_STATE" check-stage-ready --for stage3)
expect "check-stage-ready --for stage3 passes on single-track with stale Red inputs" "0:1" "$?:$(printf '%s\n' "$out_st3" | kv READY)"

# (c) Rolling stage back to stage1-planning clears stale calibration & blocks stage3!
bash "$WF_STATE" patch --json '{"stage":"stage1-planning"}' >/dev/null
expect "patch back to stage1-planning succeeds" "0" "$?"
expect "rollback to stage1-planning resets planCalibration.status to pending" "pending" "$(bash "$WF_STATE" show --summary | kv CALIBRATION_STATUS)"
out_s1_s3=$(bash "$WF_STATE" check-stage-ready --for stage3 2>&1); rc_s1_s3=$?
expect "check-stage-ready --for stage3 fails when stage is stage1-planning" "1:0" "$rc_s1_s3:$(printf '%s\n' "$out_s1_s3" | kv READY)"

# (d) check-stage-ready honors flock (cannot race with a concurrent writer holding state lock!)
LOCK1="$(dirname "$SF1")/t3-workflow-state.lock"
perl -MFcntl=:flock,O_RDWR,O_CREAT -e '
  sysopen(my $fh, $ARGV[0], O_RDWR|O_CREAT, 0600) or die $!;
  flock($fh, LOCK_EX) or die $!;
  open my $sig, ">", $ARGV[1] or die $!; print $sig "locked\n"; close $sig;
  select(undef, undef, undef, 0.8);
  close $fh;
' "$LOCK1" "$TMP/lock.ready" &
PID_LOCK=$!
while [ ! -f "$TMP/lock.ready" ]; do sleep 0.05; done
t0=$(perl -MTime::HiRes=time -e 'print time')
bash "$WF_STATE" check-stage-ready --for cleanup >/dev/null 2>&1
t1=$(perl -MTime::HiRes=time -e 'print time')
wait "$PID_LOCK"
waited=$(perl -e 'print (($ARGV[1] - $ARGV[0]) >= 0.4 ? "1" : "0")' "$t0" "$t1")
expect "check-stage-ready serialized under t3-workflow-state.lock" "1" "$waited"

# (e) Non-ASCII Chinese worktree directory & branch name preserved without mojibake!
CN_REPO="$TMP/中文工作区"
mkdir -p "$CN_REPO"
(
  cd "$CN_REPO" || exit 2
  git init -q -b main .
  git config user.email test@example.com
  git config user.name Tester
  echo hi > readme.md && git add . && git commit -qm init
  git checkout -q -b "功能分支"
  bash "$WF_STATE" init >/dev/null
  out_cn_json=$(bash "$WF_STATE" show)
  out_cn_sum=$(bash "$WF_STATE" show --summary)
  printf '%s\n' "$out_cn_json" > "$TMP/cn.json"
  printf '%s\n' "$out_cn_sum" > "$TMP/cn.sum"
)
grep -q "中文工作区" "$TMP/cn.json" && ok || bad "Chinese worktreeRoot mojibake in show JSON!"
grep -q '"taskBranch" : "功能分支"' "$TMP/cn.json" && ok || bad "Chinese taskBranch mojibake in show JSON!"
expect "Chinese taskBranch exact in show --summary" "功能分支" "$(kv TASK_BRANCH < "$TMP/cn.sum")"

cd "$WT1" || exit 2

# --- 7b. Timeouts of test-gate runs: closed schema, exact integer limits and the reset of an active run ---
# try_gate <label> <expected exit> <python statements that change the gate `tg`>
try_gate() {
  local json rev code
  json=$(bash "$WF_STATE" show | python3 -c '
import json, sys
tg = json.load(sys.stdin)["testGate"]
SAFE, SHA = 2**53 - 1, "a" * 40
LIMITS = dict(quietTimeoutSeconds=0, wallTimeoutSeconds=86400, quietSource="cli", wallSource="user-project")
SEEN = dict(elapsedMs=SAFE, quietMs=0, lockWaitProtectedMs=SAFE, activityAtTrigger="lock-wait",
            progressAfterLastLockWait=True, triggeredAt="t")
GUARD = dict(lastLockWaitAt="t", lockWaitedSeconds=SAFE, lastHolderStalledAt="t", holderStalledCount=SAFE,
             lastHolderStalledPid=SAFE)
termination = dict(SEEN, status="stalled", phase="terminating", evidenceKind="build", planningBaseline=False,
                   members=[dict(pid=SAFE, start="s")] * 64)
watch = dict(LIMITS, **GUARD, activity="running", lockWaitProtectedMs=SAFE, progressAfterLastLockWait=False,
             executionStartedAt="t", lastOutputAt="t", lastProgressAt="t", lockWaitExpiresAt="t", termination=termination)
run = dict(runId="r", pid=1, pgid=2, headSha=SHA, treeHash=SHA, tier="task-full", suiteKey="k", commandHash="k",
           commandSummary="x", startedAt="t", watch=watch)
row = dict(SEEN, runId="r", headSha=SHA, treeHash=SHA, commandSummary="x", timeoutStatus="timed_out",
           groupOutcome="ended", planningBaseline=True, endedAt="t", lastHolderStalledPid=1, holderStalledCount=0)
timeout = dict(LIMITS, **SEEN, **GUARD, groupOutcome="killed")
pending = dict(headSha=SHA, tier="task-full", commandHash="k", commandSummary="x", exitCode=124, durationMs=1, failedAt="t",
               diagnosisRequired=True, timeoutStatus="stalled", timeout=timeout)
history = dict(headSha=SHA, tier="task-full", commandHash="k", exitCode=124, durationMs=1, failedAt="t",
               causeCategory="flaky-or-env", summary="x", preventionHint="x", diagnosedAt="t", timeoutStatus="stalled",
               timeout=timeout)
exec(sys.argv[1])
print(json.dumps(tg))' "$3")
  rev=$(printf '%s' "$json" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("revision", 0))')
  bash "$WF_STATE" update-test-gate --expected-revision "$rev" --json "$json" >/dev/null 2>"$TMP/gate.err"
  code=$?
  expect "testGate $1 ($(head -n 1 "$TMP/gate.err"))" "$2" "$code"
}
while IFS='|' read -r label code change; do
  try_gate "$label" "$code" "$change"
done <<'GATES'
watch above the safe integer range|2|watch["holderStalledCount"] = SAFE + 1; tg["activeRun"] = run
17 digits|2|watch["lockWaitedSeconds"] = 10**16; tg["activeRun"] = run
holder pid zero|2|watch["lastHolderStalledPid"] = 0; tg["activeRun"] = run
negative duration|2|termination["quietMs"] = -1; tg["activeRun"] = run
member pid above the range|2|termination["members"] = [dict(pid=SAFE + 1, start="s")]; tg["activeRun"] = run
65 members|2|termination["members"] += [dict(pid=1, start="s")]; tg["activeRun"] = run
limit above a day|2|watch["wallTimeoutSeconds"] = 86401; tg["activeRun"] = run
text as a flag|2|watch["progressAfterLastLockWait"] = "true"; tg["activeRun"] = run
unknown source|2|watch["quietSource"] = "policy"; tg["activeRun"] = run
unknown phase|2|termination["phase"] = "ended"; tg["activeRun"] = run
unknown key of watch|2|watch["extra"] = 1; tg["activeRun"] = run
unknown key of termination|2|termination["extra"] = 1; tg["activeRun"] = run
missing key of termination|2|del termination["members"]; tg["activeRun"] = run
unknown key of a diagnosis timeout|2|timeout["phase"] = "x"; tg["pendingFailureDiagnosis"] = pending
missing outcome of a history timeout|2|del timeout["groupOutcome"]; tg["failureHistory"] = [history]
unknown timeout status|2|pending["timeoutStatus"] = "late"; tg["pendingFailureDiagnosis"] = pending
21 timed out runs|2|tg["timedOutRuns"] = [dict(row, runId=str(n)) for n in range(21)]
repeated timed out run|2|tg["timedOutRuns"] = [row, row]
incomplete as a final outcome|2|tg["timedOutRuns"] = [dict(row, groupOutcome="incomplete")]
20 timed out runs, a diagnosis and its history|0|tg["timedOutRuns"] = [dict(row, runId=str(n)) for n in range(20)]; tg["pendingFailureDiagnosis"] = pending; tg["failureHistory"] = [history]
back without them|0|del tg["timedOutRuns"]; tg["pendingFailureDiagnosis"] = None; tg["failureHistory"] = []
active run without a watch|0|del run["watch"]; tg["activeRun"] = run
active run at the limits|0|tg["activeRun"] = run
GATES

out_rst=$(bash "$WF_STATE" reset --confirm 2>&1)
expect "reset refuses a run that is not settled" "2" "$?"
case "$out_rst" in *"abort-run --kill"*) ok ;; *) bad "the refusal names no way out: $out_rst" ;; esac
[ -f "$SF1" ] && ok || bad "a refused reset removed the state"
cp "$SF1" "$TMP/active.json"
ARCH=$(bash "$WF_STATE" reset --confirm --force | kv ARCHIVED)
[ -n "$ARCH" ] && [ ! -e "$SF1" ] && grep -q '"termination"' "$ARCH" && ok || bad "reset --force did not archive the active run"
cp "$TMP/active.json" "$SF1"
try_gate "without the active run" "0" 'tg["activeRun"] = None'

# Reset archives cleanly
out_rst=$(bash "$WF_STATE" reset --confirm)
expect "reset --confirm succeeds once all delegates terminal" "0" "$?"
ARCH=$(printf '%s\n' "$out_rst" | kv ARCHIVED)
[ -f "$ARCH" ] && [ ! -e "$SF1" ] && ok || bad "reset did not archive $SF1 cleanly!"

# Symlink refusal
ln -s "$ARCH" "$SF1"
bash "$WF_STATE" show --summary >/dev/null 2>&1
expect "symlink at STATE_FILE refused fail-closed" "2" "$?"
rm -f "$SF1"

# --- 8. Cross-skill guardrails, t3-delegate-dispatch.sh & install-skills verification ---
for f in \
  "$REPO_ROOT/plugins/t3-cr-loop/references/review-protocol.md" \
  "$REPO_ROOT/plugins/t3-cr-loop/skills/t3-cr-loop/SKILL.md" \
  "$REPO_ROOT/plugins/t3-cr-loop/skills/t3-cr-loop-merge/SKILL.md" \
  "$REPO_ROOT/plugins/t3-cr-loop/skills/t3-cr-loop-pr/SKILL.md" \
  "$REPO_ROOT/plugins/t3-tri-plan/references/plan-protocol.md" \
  "$REPO_ROOT/plugins/t3-tri-plan/skills/t3-tri-plan/SKILL.md" \
  "$REPO_ROOT/plugins/t3-workflow/skills/t3-tdd-adversarial/SKILL.md" \
  "$REPO_ROOT/plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md" \
  "$REPO_ROOT/plugins/t3-workflow/skills/t3-branch-dispatcher/SKILL.md"
do
  grep -q "T3_ACP_MCP_NODE" "$f" && grep -q "t3-delegate-dispatch.sh" "$f" && grep -q "approval-required" "$f" && ok || bad "missing ACP/t3-delegate-dispatch.sh/approval-required guardrail in $f"
done
# I-10 static skill-surface guardrail: Main Window skill MUST NOT contain direct t3-flow.py prepare|bind|consume instructions.
if grep -Eq 't3-flow\.py[[:space:]]+(prepare|bind|consume)\b|"\$FLOW"[[:space:]]+(prepare|bind|consume)\b' "$REPO_ROOT/plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md"; then
  bad "t3-branch-coordinator/SKILL.md must not invoke t3-flow.py prepare|bind|consume directly (I-10)"
else
  ok
fi
for ref in \
  "$REPO_ROOT/plugins/t3-workflow/references/coordinator-templates.md" \
  "$REPO_ROOT/plugins/t3-workflow/references/legacy-coordinator.md" \
  "$REPO_ROOT/plugins/t3-workflow/references/requirement-interview.md" \
  "$REPO_ROOT/plugins/t3-workflow/references/tdd-recovery-and-edge-cases.md" \
  "$REPO_ROOT/plugins/t3-cr-loop/references/edge-cases.md" \
  "$REPO_ROOT/plugins/t3-cr-loop/references/pr-fallback-and-recovery.md"
do
  [ -f "$ref" ] && ok || bad "missing on-demand cold-path reference $ref"
done
grep -q "references/requirement-interview.md" "$REPO_ROOT/plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md" \
  && grep -q "Requirement Alignment Summary" "$REPO_ROOT/plugins/t3-workflow/references/requirement-interview.md" \
  && grep -q "low-risk" "$REPO_ROOT/plugins/t3-workflow/references/requirement-interview.md" \
  && grep -q "planDocRef" "$REPO_ROOT/plugins/t3-workflow/references/requirement-interview.md" \
  && grep -q -- "--scope-brief" "$REPO_ROOT/plugins/t3-workflow/references/stage3.md" \
  && ok || bad "t3-branch-coordinator requirement-interview / stage3 scope-brief contract missing"
grep -q "All agent-to-agent interactions and internal artifacts MUST be in English" "$REPO_ROOT/plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md" \
  && grep -q "English-only inter-agent communication" "$REPO_ROOT/plugins/t3-workflow/skills/t3-branch-dispatcher/SKILL.md" \
  && grep -q "Use English for all inter-agent messages" "$REPO_ROOT/plugins/t3-workflow/communication/cards.py" \
  && ok || bad "English inter-agent communication contract missing"

# 8b. Deterministic t3-delegate-dispatch.sh unit tests & cross-plugin byte-identity check
WF_DISP="$HERE/t3-delegate-dispatch.sh"
CR_DISP="$REPO_ROOT/plugins/t3-cr-loop/scripts/t3-delegate-dispatch.sh"
TP_DISP="$REPO_ROOT/plugins/t3-tri-plan/scripts/t3-delegate-dispatch.sh"
cmp -s "$WF_DISP" "$CR_DISP" && cmp -s "$WF_DISP" "$TP_DISP" && ok || bad "t3-delegate-dispatch.sh diverged across plugins"

DISP_TASK="$TMP/disp-task.md"
printf 'Line 1: Strictly READ-ONLY\nLine 2: 中文 '\''quotes'\'' "dbl" $var `cmd`\n' > "$DISP_TASK"
out_dry=$(bash "$WF_DISP" \
  --provider codex --driver-kind codex --model gpt-6.2-sol \
  --options-json '{"reasoningEffort":"high"}' \
  --role review --isolation shared --mode async \
  --client-request-id cid-1 --title "[marker] Review" \
  --task-file "$DISP_TASK" --dry-run)
expect "t3-delegate-dispatch --dry-run exits 0" "0" "$?"
perl -MJSON::PP -e '
  my $j = JSON::PP->new->utf8->decode($ARGV[0]);
  die "runtimeMode must be omitted by default" if exists $j->{runtimeMode};
  die "bad role" unless ($j->{role} // "") eq "review";
  die "bad isolation" unless ($j->{isolation} // "") eq "shared";
  die "bad mode" unless ($j->{mode} // "") eq "async";
  die "bad cid" unless ($j->{clientRequestId} // "") eq "cid-1";
  die "bad title" unless ($j->{title} // "") eq "[marker] Review";
  die "bad provider" unless ($j->{target}{providerInstanceId} // "") eq "codex";
  die "bad driverKind" unless ($j->{target}{driverKind} // "") eq "codex";
  die "bad model" unless ($j->{target}{model} // "") eq "gpt-6.2-sol";
  die "bad options" unless ($j->{target}{options}{reasoningEffort} // "") eq "high";
  die "bad task" unless index($j->{task}, "Strictly READ-ONLY") == 8;
' -- "$out_dry"
expect "default payload omits runtimeMode & matches strict schema" "0" "$?"

# --task-file - (stdin) & --runtime-mode inherit both omit runtimeMode
out_stdin=$(printf 'stdin brief\n' | bash "$WF_DISP" --provider claudeAgent --model claude-opus-5-5 --role implementation --isolation worktree --runtime-mode inherit --task-file - --dry-run)
expect "stdin + inherit runtime-mode exits 0" "0" "$?"
perl -MJSON::PP -e 'my $j = JSON::PP->new->utf8->decode($ARGV[0]); die if exists $j->{runtimeMode}; die unless $j->{isolation} eq "worktree" && $j->{task} eq "stdin brief\n";' -- "$out_stdin"
expect "stdin + inherit omits runtimeMode" "0" "$?"

# Fail-closed rejections: approval-required without opt-in, invalid role, confused create_threads flags, bad options JSON
bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role review --task "hi" --runtime-mode approval-required --dry-run >/dev/null 2>&1
expect "refuses --runtime-mode approval-required without opt-in" "2" "$?"
out_opt=$(bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role review --task "hi" --runtime-mode approval-required --allow-approval-required --dry-run)
expect "allows --runtime-mode approval-required with explicit opt-in" "0" "$?"
perl -MJSON::PP -e 'my $j = JSON::PP->new->utf8->decode($ARGV[0]); die unless ($j->{runtimeMode} // "") eq "approval-required";' -- "$out_opt"
expect "opt-in approval-required emits runtimeMode" "0" "$?"
bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role reviewer --task "hi" --dry-run >/dev/null 2>&1
expect "refuses invalid role reviewer" "2" "$?"
bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role review --prompt "hi" --dry-run >/dev/null 2>&1
expect "refuses create_threads --prompt flag" "2" "$?"
bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role review --task "hi" --workspace-strategy worktree --dry-run >/dev/null 2>&1
expect "refuses t3_thread_launch --workspace-strategy flag" "2" "$?"
bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role review --task "hi" --options-json '["bad"]' --dry-run >/dev/null 2>&1
expect "refuses non-object --options-json" "2" "$?"
(unset T3_ACP_MCP_NODE; bash "$WF_DISP" --provider codex --model gpt-6.2-sol --role review --task "hi" >/dev/null 2>&1)
expect "missing T3_ACP_MCP_NODE exits 3 fail-closed" "3" "$?"

# Live ACP exec test with mock T3_ACP_MCP_NODE
MOCK_NODE="$TMP/mock-acp-node.sh"
MOCK_OUT="$TMP/mock-acp-args.txt"
cat > "$MOCK_NODE" <<'MOCK'
#!/usr/bin/env bash
printf 'ELECTRON=%s\nARG1=%s\nARG2=%s\nARG3=%s\nARG4=%s\n' "${ELECTRON_RUN_AS_NODE:-}" "${1:-}" "${2:-}" "${3:-}" "${4:-}" > "$MOCK_CAPTURE"
printf '{"taskId":"mock-t1"}\n'
MOCK
chmod +x "$MOCK_NODE"
mock_res=$(MOCK_CAPTURE="$MOCK_OUT" T3_ACP_MCP_NODE="$MOCK_NODE" T3_ACP_MCP_ENTRYPOINT="/fake/bin.mjs" \
  bash "$WF_DISP" --provider codex --model gpt-6.2-sol --options-json '{"reasoningEffort":"high"}' --role review --task "check live")
expect "live ACP mock dispatch exits 0" "0" "$?"
expect "live ACP mock captures ELECTRON_RUN_AS_NODE=1 & acp-mcp-call delegate_task" \
  "1|/fake/bin.mjs|acp-mcp-call|delegate_task" \
  "$(sed -n 's/^ELECTRON=//p' "$MOCK_OUT")|$(sed -n 's/^ARG1=//p' "$MOCK_OUT")|$(sed -n 's/^ARG2=//p' "$MOCK_OUT")|$(sed -n 's/^ARG3=//p' "$MOCK_OUT")"
mock_json=$(sed -n 's/^ARG4=//p' "$MOCK_OUT")
perl -MJSON::PP -e 'my $j = JSON::PP->new->utf8->decode($ARGV[0]); die if exists $j->{runtimeMode}; die unless $j->{role} eq "review" && $j->{task} eq "check live";' -- "$mock_json"
expect "live ACP mock payload omits runtimeMode" "0" "$?"

OTHER_REPO="$TMP/other-wf-repo"
mkdir -p "$OTHER_REPO" && (cd "$OTHER_REPO" && git init -q -b main .)
bash "$WF_INSTALL" --project "$OTHER_REPO" >/dev/null
expect "t3-workflow install-skills into separate repo" "0" "$?"
expected_skills=$(find "$HERE/../skills" -mindepth 2 -maxdepth 2 -name SKILL.md | wc -l | tr -d ' ')
out_chk=$(bash "$WF_INSTALL" --project "$OTHER_REPO" --check)
expect "t3-workflow install-skills --check passes ($expected_skills skills)" "0:$expected_skills" "$?:$(printf '%s\n' "$out_chk" | grep -c '^OK ')"
bash "$WF_INSTALL" --project "$OTHER_REPO" --uninstall >/dev/null
expect "t3-workflow install-skills --uninstall clean" "0" "$?"

printf '%s passed, %s failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
