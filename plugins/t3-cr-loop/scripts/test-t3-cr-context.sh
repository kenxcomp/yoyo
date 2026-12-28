#!/usr/bin/env bash
# Exercise the native dispatch card and report against real standalone CR state.
set -euo pipefail
export T3_WORKFLOW_METRICS=0  # Never publish fixture rounds to local Insights.
HERE=$(cd "$(dirname "$0")" && pwd -P)
CTX="$HERE/t3-cr-context.pl"
REPORT="$HERE/t3-cr-report.pl"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME"
export T3_CR_LOOP_CONFIG="$TMP/config.json"
unset CR_LOOP_TIER CR_LOOP_ROUND_CAP CR_LOOP_MAX_STEP_BACKS CR_LOOP_MAX_ROUNDS CR_LOOP_MAX_CLASS_REOPENS CR_LOOP_SKIP_P3
state() { bash "$HERE/t3-cr-state.sh" "$@"; }
reject() {
    if "$@" >"$TMP/rejected" 2>"$TMP/error"; then
        printf 'Unexpected success: %s\n' "$*" >&2
        exit 1
    fi
    test ! -s "$TMP/rejected"
}
start_round() {
    local result
    result=$(state prepare --purpose "$1" --mode "$2" --base main --slots "$3" --owner owner "${@:4}")
    dir=$(printf '%s\n' "$result" | sed -n 's/^ROUND_DIR=//p')
}
claim() {
    slot=$1
    attempt=$2
    request=$(state claim-slot "$dir" --slot "$slot" --attempt "$attempt" --owner owner \
        --provider 'private-provider' --model 'test|model' --options-json '{"effort":"private-option"}' |
        sed -n 's/^CLIENT_REQUEST_ID=//p')
    perl "$CTX" card "$dir" owner "$request" > "$TMP/card"
    digest=$(tail -1 "$TMP/card" | awk '{print $NF}')
    test "$(head -1 "$TMP/card")" = "$request"
    test "$(wc -c < "$TMP/card")" -lt "$(wc -c < "$dir/prompt.md")"
}
dispatch() {
    state record-dispatch "$dir" --slot "$slot" --attempt "$attempt" --owner owner \
        --task-id "task-$slot" --child-thread-id "child-$slot" --child-run-id run >/dev/null
}
complete() {
    state record-result "$dir" --slot "$slot" --attempt "$attempt" --owner owner \
        --task-id "task-$slot" --input "$1" >/dev/null
}
read_prompt() {
    perl "$CTX" read "$request" "$digest" > "$TMP/read"
    grep -q 'MUST satisfy BOTH' "$TMP/read"
    grep -q 'policy-boundary' "$TMP/read"
    grep -q 'STRICT OUTPUT CONTRACT' "$TMP/read"
    grep -q 'PROJECT GUIDANCE' "$TMP/read"
    if grep -Eq 'private-provider|private-option|private-approval|child-slot|active_round.json|task-slot|ledger.md' "$TMP/read" "$TMP/card"; then
        echo 'Unexpected role data' >&2
        exit 1
    fi
}
mkdir "$TMP/main repo"
cd "$TMP/main repo"
git init -qb main
git config user.name test
git config user.email test@example.invalid
printf 'base\n' > app
git add app
git commit -qm base
git worktree add -qb feat/test "$TMP/仓库 'test"
cd "$TMP/仓库 'test"
printf 'change\n' >> app
git commit -qam change
state init >/dev/null
cat > "$TMP/input" <<'JSON'
{"summary":"问题","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"issue","location":"app:1","pattern":"invariant","still_wrong":"","instances":["app:1"],"fix":"obsolete-fix","prevent":"guard"}],"step_back":[],"out_of_scope":[{"location":"app:1","note":"outside"}]}
JSON
printf '%s\n' '{"summary":"ok","verdict":"clean","findings":[],"step_back":[],"out_of_scope":[]}' > "$TMP/clean"

start_round initial-full full slot1,slot2
first=$dir
claim slot1 1
reject perl "$CTX" card "$dir" other-owner "$request"
reject perl "$CTX" card "$dir/../bad" owner "$request"
reject perl "$CTX" read "$request" invalid
read_prompt
grep -q 'whole branch diff' "$TMP/read"
echo changed > unintended
reject perl "$CTX" read "$request" "$digest"
rm unintended
cp "$dir/active_round.json" "$TMP/active"
sed '1s/{/{"round":1,/' "$TMP/active" > "$dir/active_round.json"
reject perl "$CTX" read "$request" "$digest"
sed 's/private-option/replaced-option/' "$TMP/active" > "$dir/active_round.json"
reject perl "$CTX" read "$request" "$digest"
sed 's/private-provider//g' "$TMP/active" > "$dir/active_round.json"
reject perl "$CTX" card "$dir" owner "$request"
reject perl "$REPORT" owner "$dir"
sed 's/:slot1:a1/:slot2:a1/' "$TMP/active" > "$dir/active_round.json"
reject perl "$REPORT" owner "$dir"
cp "$TMP/active" "$dir/active_round.json"
perl "$REPORT" owner "$dir" | grep -q unclaimed
cp "$dir/prompt.md" "$TMP/prompt"
echo changed >> "$dir/prompt.md"
reject perl "$CTX" read "$request" "$digest"
mv "$dir/prompt.md" "$TMP/modified"
ln -s "$TMP/prompt" "$dir/prompt.md"
reject perl "$CTX" read "$request" "$digest"
rm "$dir/prompt.md"
cp "$TMP/prompt" "$dir/prompt.md"
git worktree add -qb other "$TMP/other"
(cd "$TMP/other" && reject perl "$CTX" read "$request" "$digest")
dispatch
read_prompt
complete "$TMP/input"
reject perl "$CTX" read "$request" "$digest"
claim slot2 1
dispatch
state update-slot "$dir" --slot "$slot" --owner owner --attempt 1 --state failed >/dev/null
old=$request
old_digest=$digest
claim slot2 2
dispatch
reject perl "$CTX" read "$old" "$old_digest"
state update-slot "$dir" --slot "$slot" --owner owner --attempt 2 --state failed >/dev/null
state finish "$dir" --partial-approved $'test approval); absent slots: example\nprivate-approval 中文' > "$TMP/finish" || { cat "$TMP/finish"; exit 1; }
state note $'accepted-risk boundary example\n  Fix: keep this author note' >/dev/null
perl "$REPORT" owner "$first" > "$TMP/first.md"
grep -Fq 'test\|model a2 failed' "$TMP/first.md"
grep -q 'C1' "$TMP/first.md"
reject perl "$REPORT" wrong "$first"
cp "$first/active_round.json" "$TMP/finished"
reject state cancel-round "$first" --owner owner
cmp "$TMP/finished" "$first/active_round.json"
# Simulate a contradictory seal without relying on cancellation to corrupt it.
sed '/"status" *:/s/"finished"/"cancelled"/' "$TMP/finished" > "$first/active_round.json"
reject perl "$REPORT" owner "$first"
cp "$TMP/finished" "$first/active_round.json"
git -C "$TMP/main repo" commit --allow-empty -qm move-base
perl "$REPORT" owner "$first" | grep -q historical
git -C "$TMP/main repo" reset --quiet --soft HEAD^

since=$(git rev-parse HEAD)
printf 'fix\n' >> app
git commit -qam fix
start_round incremental incremental slot1 --since "$since"
second=$dir
claim slot1 1
dispatch
read_prompt
grep -q "git diff $since..$(git rev-parse HEAD)" "$TMP/read"
grep -q 'obsolete-fix' "$TMP/read"
complete "$TMP/input"
state finish "$dir" > "$TMP/finish" || { cat "$TMP/finish"; exit 1; }
since=$(git rev-parse HEAD)
printf 'fix 2\n' >> app
git commit -qam fix2
start_round incremental incremental slot1 --since "$since"
third=$dir
claim slot1 1
dispatch
read_prompt
test "$(grep -c 'obsolete-fix' "$TMP/read")" = 1
test "$(grep -c 'Pattern: invariant' "$TMP/read")" = 2
grep -q 'accepted-risk boundary example' "$TMP/read"
grep -q 'Fix: keep this author note' "$TMP/read"
grep -q 'Partial council approved.' "$TMP/read"
cp "$first/ledger-fragment.md" "$TMP/fragment"
echo changed >> "$first/ledger-fragment.md"
reject perl "$CTX" read "$request" "$digest"
cp "$TMP/fragment" "$first/ledger-fragment.md"
perl "$CTX" expand "$request" "$digest" > "$TMP/all"
test "$(grep -c 'obsolete-fix' "$TMP/all")" = 2
if grep -Eq 'private-provider|private-approval' "$TMP/all"; then exit 1; fi
complete "$TMP/clean"
state finish "$dir" > "$TMP/finish" || { cat "$TMP/finish"; exit 1; }

for purpose in confirmation-full post-rebase-confirmation step-back; do
    mode=full
    if [ "$purpose" = step-back ]; then mode=step-back; fi
    start_round "$purpose" "$mode" slot1
    claim slot1 1
    read_prompt
    test "$(grep -c 'obsolete-fix' "$TMP/read")" = 2
    if [ "$purpose" = step-back ]; then
        grep -q 'FULL ledger' "$TMP/read"
    else
        grep -q 'CONVERGENCE VERIFICATION ONLY' "$TMP/read"
    fi
    state note 'changed while reviewing' >/dev/null
    reject perl "$CTX" read "$request" "$digest"
    state cancel-round "$dir" --owner owner >/dev/null
    perl "$REPORT" owner "$dir" | grep -q cancelled
done

perl "$REPORT" owner "$third" "$first" "$second" > "$TMP/report.md"
perl "$REPORT" owner "$first" "$second" "$third" | cmp - "$TMP/report.md"
perl "$REPORT" --index owner "$first" "$second" "$third" > "$TMP/index"
grep -q "$(shasum -a 256 "$TMP/index" | awk '{print $1}')" "$TMP/report.md"
grep -q 'historical' "$TMP/report.md"
grep -q '0/0/1/0' "$TMP/report.md"
reject perl "$REPORT" owner "$first" "$third"
reject perl "$REPORT" owner "$first" "$first"
echo changed >> "$first/result-slot1-a1.json"
reject perl "$REPORT" owner "$first"
rm "$third/verdict"
reject perl "$REPORT" owner "$third"
start_round initial-full full slot1
claim slot1 1
git commit --allow-empty -qm drift
reject perl "$CTX" read "$request" "$digest"
test -z "$(git status --porcelain)"
echo 'CR context and evidence tests passed'
