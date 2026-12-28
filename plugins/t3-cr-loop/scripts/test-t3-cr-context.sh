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
    test "$(grep -c '^Review tier: ' "$TMP/read")" = 1
    grep -A1 '^Round: ' "$TMP/read" | grep -qx "Review tier: ${CR_LOOP_TIER:-high-risk}"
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

# Classifier table: expected answer | location | title | pattern | fix.
mkdir "$TMP/classify"
cd "$TMP/classify"
git init -qb main
git config user.name test
git config user.email test@example.invalid
mkdir -p src tests/.github AppUITests kit/Tests spec fixtures web latests
printf 'x\n' | tee src/panel.py src/SpeedTest.swift src/shared.py tests/test_panel.py tests/shared.py tests/README.md \
    tests/CLAUDE.md tests/package.json tests/.github/ci.yml AppUITests/Panel.swift kit/Tests/Panel.swift spec/panel.rb \
    fixtures/panel.json web/panel.test.tsx web/panel.spec.js web/panel_test.go web/PanelTests.swift 'web/test-a b.sh' \
    latests/panel.py Makefile >/dev/null
ln -s ../src/panel.py tests/test_link.py
git add .
git commit -qm base
printf 'x\n' > tests/test_untracked.py
cat > "$TMP/classify.pl" <<'PERL'
use strict; use warnings; use CRSeverity;
my $commit = `git rev-parse HEAD`; chomp $commit;
my $bad = 0;
sub finding {
    my %f = (severity => 'P2', location => 'tests/test_panel.py:1', title => 'Assertion is too loose',
             pattern => 'The assertion accepts any nonempty label', still_wrong => '',
             fix => 'Adjust the test', prevent => 'Review the test', @_);
    $f{instances} //= [$f{location}];
    return \%f;
}
sub check {
    my ($want, $name, $merged, $contributors, $reported) = @_;
    my $got = join ',', CRSeverity::test_only_indices(root => '.', commit => $commit, merged => $merged,
        contributors => $contributors // [map { [$_] } @$merged], reported => $reported // $merged);
    return if $got eq $want;
    $bad = 1;
    print STDERR "classifier: $name: expected '$want', got '$got'\n";
}
while (my $line = <STDIN>) {
    chomp $line;
    next if $line =~ /\A(?:#|\z)/;
    my ($want, $location, $title, $pattern, $fix) = split /\s*\|\s*/, $line;
    my @set = grep { defined $_->[1] && length $_->[1] }
        [location => $location], [title => $title], [pattern => $pattern], [fix => $fix];
    check($want eq 'yes' ? 0 : '', $line, [finding(map { @$_ } @set)]);
}
my $good = finding();
check('', 'one instance in production', [finding(instances => ['tests/test_panel.py:1', 'src/panel.py:1'])]);
check('', 'evidence of one contributor', [$good], [[$good, finding(still_wrong => 'src/panel.py drops the label')]]);
check('', 'merge rationale', [finding(merge_rationale => 'Both describe a crash')]);
check('', 'new evidence of a reopened class', [finding(reopens => 'C1', still_wrong => 'The toggle still ignores repeated taps')]);
check('0', 'reopened without new evidence', [finding(reopens => 'C1', still_wrong => 'The assertion is still loose')]);
check('', 'P1 in another slot', [$good], undef, [$good, finding(severity => 'P1')]);
check('', 'P0 in the merge', [$good, finding(severity => 'P0')]);
check('0,2', 'only the qualifying P2', [$good, finding(location => 'src/panel.py:1'), $good, finding(severity => 'P3')]);
eval { CRSeverity::test_only_indices(root => '.', commit => 'missing', merged => [$good], contributors => [[$good]], reported => []) };
$bad = 1, print STDERR "classifier: a Git failure was ignored\n" unless $@;
exit $bad;
PERL
perl -I"$HERE" "$TMP/classify.pl" 2>"$TMP/error" <<'TABLE' || { grep '^classifier' "$TMP/error" >&2 || cat "$TMP/error" >&2; exit 1; }
# paths
yes | tests/test_panel.py
yes | ./tests/test_panel.py:1-3
yes | tests/test_panel.py:1:2
yes | AppUITests/Panel.swift:1
yes | kit/Tests/Panel.swift:1
yes | web/panel.test.tsx:1
yes | web/panel.spec.js:1
yes | web/panel_test.go:1
yes | web/PanelTests.swift:1
yes | web/test-a b.sh:1
no | src/panel.py:1
no | src/SpeedTest.swift:1
no | spec/panel.rb:1
no | fixtures/panel.json:1
no | latests/panel.py:1
no | tests/README.md:1
no | tests/CLAUDE.md:1
no | tests/package.json:1
no | tests/.github/ci.yml:1
no | tests/test_link.py:1
no | tests/test_untracked.py:1
no | tests/missing/test_panel.py:1
no | tests/../tests/test_panel.py:1
no | /tests/test_panel.py:1
no | tests/*.py
no | tests
no | tests/test_panel.py:1, web/panel.test.tsx:1
no | tests/test_panel.py:one
# guaranteed statements, also with a neutral phrase
yes | | Assertion is too loose | The assertion accepts any nonempty label; no production defect
yes | | Weak assertion in panel test | [test-only:assertion] Weak assertion on the label. There is no production defect.
yes | | Unclear test name | Test naming does not follow the suite style, production behavior is correct
yes | | Missing synthetic edge test | No test for a contrived empty label (no production impact)
yes | | Test assumes a narrow environment | The test assumes the locale of the host
yes | | Missing mutation proof | No mutation proof for the color change, no production change
yes | | Obsolete snapshot test | The snapshot test expects the removed sidebar layout
# same kinds in other words, one side only
yes | | Panel label | [test-only:assertion] The assertion is overly permissive
yes | | Loose assertions in tests/test_panel.py:4 | The test compares only a prefix
yes | | Snapshot test is stale | The snapshot test still expects the old color | Delete the snapshot
yes | | Stale layout tests | [test-only:obsolete-ui] The layout test still describes the old sidebar
# marker without a matching statement
no | | Panel label | [test-only:style] The assertion accepts any label
no | | Save path is untested | [test-only:assertion] Save path is untested
no | | | [test-only:other] The assertion accepts any label
no | | | [test-only:assertion The assertion accepts any label
no | | Panel label | [test-only:assertion] The test compares a prefix
# real gaps, damage and defects
no | | Save path is untested | No test covers saving a draft
no | | Test deletes the real observation store | The test clears user records on the host
no | | Weak assertion | No test covers the empty state
no | | | The assertion accepts any label and the test writes into the home directory
no | | | The assertion accepts any label. The panel renders nothing.
no | | | The assertion accepts any label while the app crashes
no | | | The assertion accepts any label, production shows the old one
no | | | The assertion accepts any label from https://example.invalid
no | | | The assertion accepts any wrong total
no | | Test assumes a narrow environment | The test assumes the locale and could overwrite settings
# a second claim in words that no list knows
no | | | The assertion accepts any label and the button never fires
no | | | The assertion accepts any label, so the panel shows stale totals
no | | | Weak assertion hides that the toggle ignores taps
no | | Toggle ignores repeated taps | The assertion accepts any label
no | | | | Adjust the panel layout code and the test
no | | | | Fix the panel so it validates input
# other files in the prose
no | | | | Adjust src/panel.py
no | | | | Adjust panel.py:12 instead
no | | | | Adjust PANEL.PY
no | | | | Adjust shared.py
no | | | | Adjust the Makefile
no | | | | Adjust lib/unknown.py
no | | | | Adjust /etc/hosts
yes | | | | Adjust tests/shared.py and web/panel.test.tsx.
yes | | | | Add tests/test_new.py
TABLE

# A reclassified finding stays readable when later rounds compact the ledger.
export CR_LOOP_TIER=ui-light
state init >/dev/null
printf 'x\n' > tests/test_color.py
git switch -qc feat/polish
git add .
git commit -qm polish
start_round initial-full full slot1
claim slot1 1
dispatch
read_prompt
grep -q 'a finding about tests alone is P3' "$TMP/read"
cat > "$TMP/loose" <<'JSON'
{"summary":"loose","verdict":"findings","findings":[{"severity":"P2","reopens":"","title":"Assertion is too loose","location":"tests/test_color.py:1","pattern":"The assertion accepts any nonempty label","still_wrong":"","instances":["tests/test_color.py:1"],"fix":"Adjust the test","prevent":"Review the test"}],"step_back":[],"out_of_scope":[]}
JSON
complete "$TMP/loose"
state finish "$dir" > "$TMP/finish" || { cat "$TMP/finish"; exit 1; }
grep -qx 'VERDICT=p3-only' "$TMP/finish"
perl "$REPORT" owner "$dir" | grep -q 'C1 P2 to P3'
for round in 2 3; do
    since=$(git rev-parse HEAD)
    git commit --allow-empty -qm "round $round"
    start_round incremental incremental slot1 --since "$since"
    claim slot1 1
    dispatch
    read_prompt
    grep -qx '  Reclassified: P2 to P3 by ui-test-only-v1' "$TMP/read"
    test "$(grep -c 'Fix: Adjust the test' "$TMP/read")" = $((3 - round))
    complete "$TMP/clean"
    state finish "$dir" > "$TMP/finish" || { cat "$TMP/finish"; exit 1; }
done
echo 'CR context and evidence tests passed'
