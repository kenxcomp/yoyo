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

# Classifier table: expected answer | location | title | pattern | fix | prevent.
mkdir "$TMP/classify"
cd "$TMP/classify"
git init -qb main
git config user.name test
git config user.email test@example.invalid
mkdir -p src tests/.github AppUITests kit/Tests spec fixtures web latests
printf 'x\n' | tee src/panel.py src/SpeedTest.swift src/shared.py tests/test_panel.py coverage.rb tests/shared.py tests/README.md \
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
    my ($want, $location, $title, $pattern, $fix, $prevent) = split /\s*\|\s*/, $line;
    my @set = grep { defined $_->[1] && length $_->[1] }
        [location => $location], [title => $title], [pattern => $pattern], [fix => $fix], [prevent => $prevent];
    check($want eq 'yes' ? 0 : '', $line, [finding(map { @$_ } @set)]);
}
my $good = finding();
check('', 'one instance in production', [finding(instances => ['tests/test_panel.py:1', 'src/panel.py:1'])]);
check('', 'evidence of one contributor', [$good], [[$good, finding(still_wrong => 'src/panel.py drops the label')]]);
check('', 'merge rationale', [finding(merge_rationale => 'Both describe a crash')]);
check('', 'new evidence of a reopened class', [finding(reopens => 'C1', still_wrong => 'The toggle still ignores repeated taps')]);
check('', 'new evidence in a clause about a test', [finding(reopens => 'C1', still_wrong => 'The snapshot test shows clipped rows')]);
check('', 'a symptom on its own line', [finding(pattern => "The assertion accepts any label\nPanel flickers")]);
check('0', 'reopened without new evidence', [finding(reopens => 'C1', still_wrong => 'The assertion is still loose')]);
check('0', 'reopened in other words', [finding(reopens => 'C1', still_wrong => 'The same assertion remains loose')]);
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
yes | | Loose label assertion | [test-only:assertion] The assertion is overly permissive
no | | Panel label | [test-only:assertion] The assertion is overly permissive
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
# a product symptom in the same clause as a test word
no | | Weak assertion masks ignored taps | The assertion accepts any state
no | | Weak assertion misses unreadable dark mode text | The test assertion is too weak to notice white text on white
no | | Obsolete snapshot test | The screenshot test shows the dialog footer overlapping the final row at compact widths
no | | Stale screenshot assertion | The screenshot test shows the dialog footer overlapping the final row
no | | Obsolete snapshot test | With the snapshot test at compact widths the footer overlaps the final row
no | | Footer overlaps in the obsolete snapshot test | The snapshot test expects the old color
no | | With the obsolete snapshot test the footer overlaps | The snapshot test expects the old color
no | | Stale snapshot test, footer overlaps | The snapshot test expects the old color
no | | Panel hides label | The assertion accepts any label
no | | Weak assertion permits flicker | The assertion accepts any label
no | | Assertion is too loose to detect flicker | The assertion accepts any label
no | | Loose assertion | The label is missing in the snapshot test
no | | Loose assertion | The snapshot test has overlapping rows
yes | | The panel test has a loose assertion | The assertion accepts any color
yes | | Loose assertion in the sidebar test | The assertion accepts any color
yes | | Test names are inconsistent | In the panel test, the test name differs from the suite style
yes | | Snapshot tests are outdated | The layout test expects the former toolbar
yes | | Missing contrived edge test | No synthetic edge case in the panel tests
# each clause of title and pattern is a complete statement about a test
no | | Panel flickers | The screenshot test has a loose assertion
no | | Toggle ignores taps | The snapshot test still expects the old sidebar
no | | Weak assertion | The assertion accepts any label yet the footer overlaps
no | | Weak assertion | The assertion accepts any label & the footer overlaps
no | | Weak assertion | The assertion accepts any label.the footer overlaps
no | | Weak assertion | The snapshot test in tests/test_panel.py:4, footer overlaps the last row
no | | Weak assertion | The assertion accepts any label Panel.height clips
no | | Weak assertion | The assertion accepts any label, allowing the footer to overlap
no | | Weak assertion | The assertion accepts any label allowing the footer to overlap
no | | Weak assertion | No test expects the empty label
no | | Weak assertion | Few tests check the empty label
no | | Stale totals break snapshot tests | The snapshot test expects the old color
no | | Obsolete snapshot test | The panel expects the old sidebar
no | | Removed snapshot test | The assertion accepts any label
no | | Missing mutation proof | The color change flickers without mutation proof
no | | Missing synthetic edge test | The label is clipped for malformed color values
no | | Missing synthetic edge test | No synthetic test for saving a draft
no | | Test assumes a narrow environment | The panel assumes the locale of the host
no | | Unclear test name | The label name does not follow the suite style
no | | Weak assertion | [test-only:] The assertion accepts any label
# what a test expects, accepts or concerns is free text
yes | | Obsolete snapshot test | The snapshot test still expects the old sidebar on compact screens
yes | | Missing mutation proof | No mutation proof for the focused toolbar color change
yes | | Missing synthetic edge test | The synthetic test is missing for malformed color values
yes | | Weak assertion | The assertion in tests/test_panel.py:4 accepts any label of the compact toolbar
yes | | The panel assertion is not strict enough | The test checks only the first letter of the label
yes | | Outdated layout tests for the compact sidebar | The layout tests are stale
yes | | No synthetic test for malformed color values | [test-only:synthetic-edge] The panel test lacks a synthetic edge case for empty input
yes | | Missing UI mutation proof for the toolbar color | [test-only:mutation] The mutation proof is missing for the hover color
yes | | Test relies on the terminal font | [test-only:environment] The snapshot test depends on the time zone of the machine
yes | | Misleading test name in tests/test_panel.py | [test-only:style] The test names are inconsistent
# a remedy asks for work on tests, and on nothing else
no | | Weak assertion | The assertion accepts any label | Fix the clipped footer visible in the screenshot test
no | | Weak assertion | The assertion accepts any label | | Clamp the footer height during layout review
no | | | | Fix the footer in the snapshot test
no | | | | Fix the snapshot test by clamping the footer
no | | | | Fix the snapshot test in the panel by clamping the footer
no | | | | Fix the snapshot test with a taller footer
no | | | | Make panel match snapshots
no | | | | Clamp Footer.height
no | | | | Handle edge cases in the panel
no | | | | Fix the label comparison
no | | | | Handle hypothetical edge cases
no | | | | Match the footer height to the content
no | | | | Update the test to clamp the footer
no | | | | | Review the footer in the screenshot test
no | | | | | Add snapshot coverage for the panel header
no | | | | | Keep snapshot coverage and test coverage gaps in mind
yes | | | | Compare the exact label | Assert the full label in new tests
yes | | | | Update the snapshot test to expect the new sidebar | Do not add brittle screenshot tests
yes | | | | Replace the loose assertion with an exact comparison | Keep the existing test coverage of the label
yes | | | | Record mutation proof for the color change | Use a clear test name
yes | | | | Add a synthetic edge case for empty labels | Rely on snapshot tests for layout
# remedies that keep or use tests are no product defect
yes | | Obsolete sidebar snapshot test | [test-only:obsolete-ui] The snapshot test still expects the removed sidebar | Delete the snapshot test | Keep snapshot coverage for the current sidebar
yes | | Missing mutation proof | [test-only:mutation] No mutation proof for the color change | Keep the current visual verification
yes | | Missing mutation proof | No mutation proof was recorded for the color change | Keep the existing screenshot checks for the panel | Use exact comparisons
yes | | Missing mutation proof | No mutation proof for the color change | Use screenshots of the panel as evidence | Rely on the existing visual checks
yes | | Obsolete snapshot test | The snapshot test expects the old color | Remove the stale snapshot and keep the existing screenshot coverage | Delete old snapshots with the UI they describe
yes | | | | Tighten the assertion | Prefer exact assertions in new tests
yes | | | | Rename the test | Follow the naming convention of the suite
no | | | | Keep the snapshot test; the toggle is untested
no | | | | | Add coverage for the panel header
no | | | | | Keep coverage of the header, which has no coverage today
no | | | | | Existing coverage omits the toggle
no | | | | | The toggle is not covered
no | | | | | Add a test, there is no test for the toggle
no | | | | | Keep snapshot coverage for saving a draft
no | | | | | Keep the tests that catch lost records
no | | | | Use the screenshot to fix the footer overlap
no | | | | Keep the screenshots and clamp the panel height
no | | | | | Clamp the panel height at compact widths
no | | | | | Keep snapshot coverage for src/panel.py
no | | | | | Keep coverage.rb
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
# A recorded upgrade drops clean evidence that rests on a lowered finding.
unset CR_LOOP_TIER
expect() { test "$2" = "$3" || { printf 'tier upgrade: %s: expected "%s", got "%s"\n' "$1" "$2" "$3" >&2; exit 1; }; }
value() { sed -n "s/^$1=//p" "$TMP/out"; }
run_round() {  # purpose mode report [finish arguments]
    start_round "$1" "$2" slot1
    claim slot1 1
    dispatch
    complete "$3"
    state finish "$dir" "${@:4}" > "$TMP/out" || { cat "$TMP/out" >&2; exit 1; }
}
gate() {
    state verify-final-gate --base main > "$TMP/out" || true
    expect "$1" "$2" "$(value FINAL_GATE_OK)"
}
upgrade_branch() {  # name [tier]
    git switch -qc "$1" main
    printf 'x\n' > tests/test_color.py
    git add .
    git commit -qm "$1"
    state init --tier "${2:-ui-light}" >/dev/null
}
next_purpose() { state next --base main > "$TMP/out"; value PURPOSE; }
converge_again() {
    run_round "$1" full "$TMP/clean"
    run_round confirmation-full full "$TMP/clean"
    state mark-converged --base main > "$TMP/out"
    expect "$2: cycles used" 1/1 "$(value CYCLES_IN_BRANCH)"
    expect "$2: cycles completed" 1 "$(value CYCLES_COMPLETED)"
    gate "$2: fresh rounds pass" 1
}
export CR_LOOP_MAX_CYCLES=1
sed 's/"prevent":"Review the test"/&,"sources":["slot1","slot2"],"merged_from":[{"slot":"slot1","index":0},{"slot":"slot2","index":0}],"merge_rationale":"Same concern"/' "$TMP/loose" > "$TMP/council"
sed 's/"findings":\[/&{"severity":"P2","reopens":"","title":"Slow scroll","location":"src\/panel.py:1","pattern":"slow","still_wrong":"","instances":["src\/panel.py:1"],"fix":"cache","prevent":"measure"},/' "$TMP/loose" > "$TMP/mixed"

upgrade_branch feat/upgrade-open
run_round initial-full full "$TMP/loose"
expect 'lowered finding' p3-only "$(value VERDICT)"
run_round confirmation-full full "$TMP/clean"
expect 'streak before the upgrade' 2 "$(value CLEAN_STREAK)"
state init --tier high-risk > "$TMP/out"
expect 'streak after the upgrade' 0 "$(value CLEAN_STREAK)"
reject state mark-converged --base main
expect 'next after the upgrade' full "$(next_purpose)"
converge_again full 'upgrade before mark-converged'

upgrade_branch feat/upgrade-closed
run_round initial-full full "$TMP/loose"
run_round confirmation-full full "$TMP/clean"
state mark-converged --base main >/dev/null
gate 'recorded convergence' 1
state init >/dev/null
gate 'init without a tier' 1
state init --tier ui-light >/dev/null
gate 'the same tier' 1
CR_LOOP_TIER=high-risk gate 'a tier in the environment only' 1
state init --tier standard > "$TMP/out"
expect 'convergence after the upgrade' '' "$(value CONVERGED_HEAD)"
gate 'upgrade after mark-converged' 0
# The upgrade reopens the cycle, so the cap of one cycle leaves room for the new rounds.
expect 'next after a dropped convergence' initial-full "$(next_purpose)"
converge_again initial-full 'upgrade after mark-converged'
state init --tier high-risk >/dev/null
gate 'evidence of the new tier survives the next upgrade' 1

# The Stage 3 launch still exports ui-light. A recorded upgrade governs new rounds.
export CR_LOOP_TIER=ui-light
git switch -qc feat/upgrade-exported main
printf 'x\n' > tests/test_color.py
git add .
git commit -qm exported
state init >/dev/null
run_round initial-full full "$TMP/loose"
run_round confirmation-full full "$TMP/clean"
state mark-converged --base main >/dev/null
gate 'convergence of the exported tier' 1
state init --tier standard > "$TMP/out"
expect 'tier after the upgrade' standard "$(value CR_LOOP_TIER)"
gate 'upgrade under an exported tier' 0
expect 'next under an exported tier' initial-full "$(next_purpose)"
run_round initial-full full "$TMP/loose"
expect 'a finding under the new tier' dirty "$(value VERDICT)"
grep -qx 'cr_tier=standard' "$dir/meta"
gate 'a blocking finding under the new tier' 0
git commit --allow-empty -qm fixed
converge_again full 'upgrade under an exported tier'
CR_LOOP_TIER=high-risk state init > "$TMP/out"
expect 'a stricter environment' high-risk "$(value CR_LOOP_TIER)"
state init --tier high-risk > "$TMP/out"
expect 'a second upgrade' high-risk "$(value CR_LOOP_TIER)"
CR_LOOP_TIER=standard state init > "$TMP/out"
expect 'an environment below the second upgrade' high-risk "$(value CR_LOOP_TIER)"
state reset >/dev/null
state init > "$TMP/out"
expect 'the upgrade survives a reset' high-risk "$(value CR_LOOP_TIER)"
state init --tier ui-light > "$TMP/out"
expect 'an explicit return' ui-light "$(value CR_LOOP_TIER)"
CR_LOOP_TIER=standard state init --tier high-risk >/dev/null
state init > "$TMP/out"
expect 'an upgrade while the environment is stricter' high-risk "$(value CR_LOOP_TIER)"
unset CR_LOOP_TIER
# Without an upgrade the environment still overrides the recorded tier.
upgrade_branch feat/upgrade-none standard
CR_LOOP_TIER=ui-light state init > "$TMP/out"
expect 'no upgrade' ui-light "$(value CR_LOOP_TIER)"

# An upgrade between prepare and finish. The round keeps its result but no clean evidence.
finish_after_upgrade() {  # purpose report tier [state arguments]
    start_round "$1" full slot1
    claim slot1 1
    dispatch
    complete "$2"
    state init --tier "$3" >/dev/null
    state finish "$dir" "${@:4}" > "$TMP/out" || { cat "$TMP/out" >&2; exit 1; }
}
upgrade_branch feat/upgrade-between
finish_after_upgrade initial-full "$TMP/loose" standard
expect 'verdict as prepared' p3-only "$(value VERDICT)"
grep -q '^RECLASSIFIED=' "$TMP/out"
expect 'no streak from the old tier' 0 "$(value CLEAN_STREAK)"
cp "$TMP/out" "$TMP/sealed"
state finish "$dir" > "$TMP/out"
cmp "$TMP/sealed" "$TMP/out"
reject state mark-converged --base main
expect 'next after the open round' full "$(next_purpose)"
converge_again full 'upgrade between prepare and finish'

upgrade_branch feat/upgrade-between-confirm
run_round initial-full full "$TMP/clean"
finish_after_upgrade confirmation-full "$TMP/loose" high-risk
expect 'no longer streak from the old tier' 0 "$(value CLEAN_STREAK)"
reject state mark-converged --base main
converge_again full 'upgrade during a confirmation'

upgrade_branch feat/upgrade-between-clean
finish_after_upgrade initial-full "$TMP/clean" standard
expect 'a round without a lowered finding counts' 1 "$(value CLEAN_STREAK)"

# Only the open round knows that the environment had selected ui-light.
upgrade_branch feat/upgrade-between-env standard
export CR_LOOP_TIER=ui-light
start_round initial-full full slot1
claim slot1 1
dispatch
complete "$TMP/loose"
unset CR_LOOP_TIER
state init --tier standard >/dev/null
state finish "$dir" > "$TMP/out"
expect 'no streak from a tier of the open round' p3-only:0 "$(value VERDICT):$(value CLEAN_STREAK)"

upgrade_branch feat/upgrade-between-accept
finish_after_upgrade initial-full "$TMP/mixed" standard
expect 'mixed verdict as prepared' dirty "$(value VERDICT)"
expect 'no ruling can turn it clean' 0: "$(value RISK_ACCEPTABLE):$(value RISK_FP)$(value DISPUTE_FP)"

git switch -qc feat/upgrade-between-routine main
printf 'x\n' > tests/test_color.py
git add .
git commit -qm routine
state init --routine --tier ui-light >/dev/null
start_round initial-full full slot1,slot2
for each in slot1 slot2; do
    claim "$each" 1
    dispatch
    complete "$TMP/loose"
done
state init --tier standard >/dev/null
state finish "$dir" --merged "$TMP/council" > "$TMP/out"
expect 'no routine closure from the old tier' '' "$(value ROUTINE_BASIS)"
reject state mark-converged --base main

# A routine review closes after one council. Its escalation must not reuse that council.
git switch -qc feat/upgrade-routine main
printf 'x\n' > tests/test_color.py
git add .
git commit -qm routine
state init --routine --tier ui-light >/dev/null
start_round initial-full full slot1,slot2
for each in slot1 slot2; do
    claim "$each" 1
    dispatch
    complete "$TMP/loose"
done
state finish "$dir" --merged "$TMP/council" > "$TMP/out"
expect 'routine closure' initial-full "$(value ROUTINE_BASIS)"
state mark-converged --base main >/dev/null
gate 'routine convergence' 1
state init --tier high-risk >/dev/null
gate 'routine escalation' 0
expect 'next after a routine escalation' initial-full "$(next_purpose)"
converge_again initial-full 'routine escalation'

# Later evidence without a lowered finding stands on its own.
unset CR_LOOP_MAX_CYCLES
git switch -q feat/upgrade-open
state init --tier ui-light >/dev/null
git commit --allow-empty -qm loose
run_round initial-full full "$TMP/loose"
run_round confirmation-full full "$TMP/clean"
state mark-converged --base main >/dev/null
git commit --allow-empty -qm later
CR_LOOP_MAX_CYCLES=0 run_round initial-full full "$TMP/clean"
CR_LOOP_MAX_CYCLES=0 run_round confirmation-full full "$TMP/clean"
CR_LOOP_MAX_CYCLES=0 state mark-converged --base main >/dev/null
state init --tier high-risk >/dev/null
gate 'an older lowered finding' 1

# A convergence carried over a rebase, and an interrupted finish, count the same.
upgrade_branch feat/upgrade-rebased
run_round initial-full full "$TMP/loose"
run_round confirmation-full full "$TMP/clean"
state mark-converged --base main >/dev/null
git switch -q main
printf 'moved\n' > src/moved.py
git add .
git commit -qm move
git switch -q feat/upgrade-rebased
git rebase -q main
run_round post-rebase-confirmation full "$TMP/clean"
state mark-converged --post-rebase --base main >/dev/null
gate 'post-rebase convergence' 1
state init --tier high-risk >/dev/null
gate 'upgrade after a rebase' 0

upgrade_branch feat/upgrade-replay
state_file=$(state paths | sed -n 's/^STATE=//p')
start_round initial-full full slot1
claim slot1 1
dispatch
complete "$TMP/loose"
cp "$state_file" "$TMP/state"
state finish "$dir" >/dev/null
cp "$TMP/state" "$state_file"
rm "$dir/finished"
printf 'tx_dir=%s\ntx_branch=feat/upgrade-replay\ntx_kind=finish\ntx_round_dir=%s\n' "$dir/tx" "$dir" > "$(dirname "$state_file")/pending.tx"
state init --tier standard > "$TMP/out"
test -f "$dir/finished"
expect 'streak of a replayed round' 0 "$(value CLEAN_STREAK)"

# Accepting the other findings of such a round would also make it count as clean.
upgrade_branch feat/upgrade-accept
run_round initial-full full "$TMP/mixed"
expect 'mixed round' dirty "$(value VERDICT)"
risk=$(value RISK_FP)
state_file=$(state paths | sed -n 's/^STATE=//p')
cp "$state_file" "$TMP/state"
state accept-risk "$risk" --all --base main --reason 'known and small' > "$TMP/out"
expect 'accepted round' 2 "$(value CLEAN_STREAK)"
state init --tier high-risk > "$TMP/out"
expect 'accepted round after the upgrade' 0 "$(value CLEAN_STREAK)"
cp "$TMP/state" "$state_file"
state init --tier high-risk >/dev/null
reject state accept-risk "$risk" --all --base main --reason 'known and small'
expect 'next after dropped decisions' full "$(next_purpose)"
echo 'CR context and evidence tests passed'
