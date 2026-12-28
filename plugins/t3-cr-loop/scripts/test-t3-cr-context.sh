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

# Classifier table: expected answer | location | title | pattern | fix | prevent | still_wrong | merge_rationale.
# marked:<kind> qualifies only with that marker, no:<kind> neither with nor without it.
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
printf '# Guidance\n\nYou MUST run the full suite before shipping.\n' > REVIEW.md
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
sub marked {
    my ($kind, @fields) = @_;
    my $f = finding(@fields);
    $f->{pattern} = "[test-only:$kind] $f->{pattern}";
    return $f;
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
    my ($want, @value) = split /\s*\|\s*/, $line;
    my @field = qw(location title pattern fix prevent still_wrong merge_rationale);
    my @set = map { length($value[$_] // '') ? ($field[$_] => $value[$_]) : () } 0 .. $#field;
    my ($answer, $kind) = split /:/, $want;
    check($answer eq 'yes' ? 0 : '', "$line (as written)", [finding(@set)]);
    check($answer eq 'marked' ? 0 : '', "$line (with the marker)", [marked($kind, @set)]) if $kind;
}
# One frame per field: only the target differs, and only the marked harmless one qualifies.
my %frame = (title => 'Loose assertion on %s', pattern => 'The assertion is too weak on %s',
             still_wrong => 'The snapshot test still checks %s', fix => 'Update the test for %s',
             prevent => 'Review the snapshot test of %s', merge_rationale => 'Both reports concern the test of %s');
for my $field (sort keys %frame) {
    for my $symptom ('the clipped footer', 'the footer overlapping the last row', 'unreadable dark mode text',
                     'the panel flickering during resize', 'the misaligned toolbar', 'a toggle that ignores taps',
                     'an invisible label', 'a button that does not respond', 'a panel that renders nothing') {
        my $text = sprintf $frame{$field}, $symptom;
        check('', "$field: $text", [finding($field => $text)]);
        check('', "$field: $text (marked)", [marked('assertion', $field => $text)]);
    }
    my $text = sprintf $frame{$field}, 'the compact toolbar label';
    check('', "$field: $text", [finding($field => $text)]);
    check(0, "$field: $text (marked)", [marked('assertion', $field => $text)]);
}
my $good = finding();
my $claim = marked('assertion', pattern => 'The test only asserts that the label is nonempty');
check('', 'one instance in production', [finding(instances => ['tests/test_panel.py:1', 'src/panel.py:1'])]);
check('', 'one marked instance in production', [marked('assertion', instances => ['tests/test_panel.py:1', 'src/panel.py:1'])]);
check('', 'evidence of one contributor', [$good], [[$good, finding(still_wrong => 'src/panel.py drops the label')]]);
check('', 'symptom of one contributor', [$claim], [[$claim, marked('assertion', still_wrong => 'The snapshot test shows clipped rows')]]);
check('', 'marker lost in the merge', [finding(pattern => 'The test only asserts that the label is nonempty')], [[$claim, $claim]]);
check('0', 'marker kept in the merge', [$claim], [[$claim, $claim]]);
check('0', 'one report without a marker', [$good], [[$good, marked('assertion')]]);
check('', 'a symptom on its own line', [marked('assertion', pattern => "The assertion accepts any label\nPanel flickers")]);
check('0', 'reopened without new evidence', [finding(reopens => 'C1', still_wrong => 'The assertion is still loose')]);
check('0', 'reopened in other words', [finding(reopens => 'C1', still_wrong => 'The same assertion remains loose')]);
check('', 'P1 in another slot', [$claim], undef, [$claim, finding(severity => 'P1')]);
check('', 'P0 in the merge', [$claim, finding(severity => 'P0')]);
check('0,2', 'only the qualifying P2', [$good, finding(location => 'src/panel.py:1'), $claim, finding(severity => 'P3')]);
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
# complete statements, also with a neutral phrase
yes | | Assertion is too loose | The assertion accepts any nonempty label; no production defect
yes | | Weak assertion in panel test | [test-only:assertion] Weak assertion on the label. There is no production defect.
yes | | Unclear test name | Test naming does not follow the suite style, production behavior is correct
yes | | Missing synthetic edge test | No test for a contrived empty label (no production impact)
yes | | Test assumes a narrow environment | The test assumes the locale of the host
yes | | Missing mutation proof | No mutation proof for the color change, no production change
yes | | Obsolete snapshot test | The snapshot test expects the removed sidebar layout
yes | | Loose assertion | The snapshot test is obsolete
yes | | Missing mutation proof | Missing mutation proof
yes | | No synthetic edge test | No synthetic edge test | Update the test | | | Same concern
yes | | | | Tighten the assertion | Delete the snapshot | | Same concern in the panel test
# any other wording needs the marker
marked:assertion | | Loose label assertion | The assertion is overly permissive
marked:assertion | | Loose assertions in tests/test_panel.py:4 | The test compares only a prefix
marked:assertion | | The panel test has a loose assertion | The assertion accepts any color
marked:assertion | | Weak assertion | The assertion in tests/test_panel.py:4 accepts any label of the compact toolbar
marked:assertion | | The panel assertion is not strict enough | The test checks only the first letter of the label
marked:assertion | | Weak panel test | The test only asserts that the label is nonempty
marked:assertion | | Weak panel test | The test checks the title and compares only a prefix of the label, but it accepts any color
marked:assertion | | Weak assertion | The assertion accepts any label, because the test reads only the first letter
marked:obsolete-ui | | Snapshot test is stale | The snapshot test still expects the old color | Delete the snapshot
marked:obsolete-ui | | Stale layout tests | The layout test still describes the old sidebar
marked:obsolete-ui | | Snapshot tests are outdated | The layout test expects the former toolbar
marked:obsolete-ui | | Obsolete snapshot test | The snapshot test still expects the old sidebar on compact screens
marked:obsolete-ui | | Outdated layout tests for the compact sidebar | The layout tests are stale
marked:obsolete-ui | | Stale snapshot | The snapshot test still references the old sidebar and toolbar
marked:style | | Test names are inconsistent | In the panel test, the test name differs from the suite style
marked:style | | Misleading test name in tests/test_panel.py | The test names are inconsistent
marked:synthetic-edge | | Missing contrived edge test | No synthetic edge case in the panel tests
marked:synthetic-edge | | Missing synthetic edge test | The synthetic test is missing for malformed color values
marked:synthetic-edge | | No synthetic test for malformed color values | The panel test lacks a synthetic edge case for empty input
marked:mutation | | Missing mutation proof | No mutation proof for the focused toolbar color change
marked:mutation | | Missing UI mutation proof for the toolbar color | The mutation proof is missing for the hover color
marked:environment | | Test relies on the terminal font | The snapshot test depends on the time zone of the machine
marked:environment | | Snapshot test depends on the host | The snapshot test assumes one terminal font
# names of tests and assertions, and what a weak test would let pass
marked:synthetic-edge | | Missing edge case for an empty title | The suite has no synthetic edge case for an empty title. No production defect. | Add an edge case for an empty title to the suite
marked:style | | Test name does not describe its case | test_panel_2 is named after its index and not after the behavior it checks | Rename it to test_panel_shows_label | Follow the naming style of the suite
marked:assertion | | Test asserts only a prefix | The test asserts only the label prefix, not the full label
marked:assertion | | Assertion checks a substring only | test_label uses only assertIn, so extra text in the label would pass | Use assertEqual with the full label
marked:assertion | | | The assertion accepts any label, so a wrong label would still pass
marked:assertion | | | testLabelText only calls XCTAssertNotNil, so an incorrect color could go unnoticed | Use XCTAssertEqual for the label
marked:obsolete-ui | | Obsolete snapshot test | SidebarSnapshotTests still describes the removed sidebar | Delete SidebarSnapshotTests
no:assertion | | | The assertion accepts any label, so the footer could cover the last row
no:assertion | | | The assertion accepts any label, so a lost record would go unnoticed
no:assertion | | | The test uses assertEqual, not the panel height, and the footer covers the last row
no:synthetic-edge | | Missing synthetic edge test | In the edge case the panel jumps sideways
no:assertion | | | | Use the test color with the panel
no:assertion | | | | | | The SpeedTest jumps
no:assertion | | | | Restore the sidebar color
# the marker needs a statement of its own kind about a test
no:style | | Panel test | The assertion accepts any label
no | | | [test-only:mutation] The assertion accepts any label
no:assertion | | Save path is untested | Save path is untested
no:assertion | | Panel label | The assertion is overly permissive
no:assertion | | Panel test | The test reads a prefix
no | | | [test-only:other] The assertion accepts any label
no | | | [test-only:] The assertion accepts any label
no | | | [test-only:assertion The assertion accepts any label
no | | | The assertion accepts any label [test-only:assertion]
# real gaps, damage and defects
no:assertion | | Save path is untested | No test covers saving a draft
no:synthetic-edge | | Missing synthetic edge test | No synthetic test for saving a draft
no:environment | | Test deletes the real observation store | The test clears user records on the host
no:assertion | | Weak assertion | No test covers the empty state
no:assertion | | | The assertion accepts any label and the test writes into the home directory
no:assertion | | | The assertion accepts any label while the app crashes
no:assertion | | | The assertion accepts any label, production shows the old one
no:assertion | | | The assertion accepts any label from https://example.invalid
no:assertion | | | The assertion accepts any wrong total
no:environment | | Test assumes a narrow environment | The test assumes the locale and could overwrite settings
no:assertion | | | | | | | Both describe a crash
# an observed interface symptom, in every field
no:assertion | | Loose layout assertion | The screenshot test checks the footer overlapping the final row at compact widths
no:assertion | | Loose layout assertion | The screenshot test describes the dialog footer overlapping the final row at compact widths
no:obsolete-ui | | Obsolete snapshot test | The screenshot test shows the dialog footer overlapping the final row at compact widths
no:assertion | | Loose assertion | The snapshot matches the clipped footer on compact screens
no:assertion | | | The snapshot test accepts any footer overlapping the last row
no:assertion | | | The assertion is too weak on unreadable dark mode text
no:assertion | | | The assertion accepts any clipped footer overlap
no:environment | | | The test assumes the toggle ignores repeated taps
no:assertion | | Weak assertion for the toggle ignoring taps
no:assertion | | Loose assertion on the panel flickering during resize
no:assertion | | | | | | The snapshot test still checks the clipped footer at compact widths
no:assertion | | | | | | The toggle still ignores repeated taps
no:assertion | | | | | | | Both slots confirm the footer overlaps the last row at compact widths
no:assertion | | | | Update the test for the clipped footer overlap
no:assertion | | | | Expect non-overlapping compact footers
no:assertion | | | | | Clamp the overlapping footer
no:assertion | | Weak assertion hides that the toggle ignores taps
no:assertion | | Weak assertion permits flicker
no:obsolete-ui | | Stale snapshot test, footer overlaps | The snapshot test expects the old color
no:obsolete-ui | | With the obsolete snapshot test the footer overlaps | The snapshot test expects the old color
# a second statement with a subject of its own, in words that no list knows
no:assertion | | | The assertion accepts any label and the button never fires
no:assertion | | | The assertion accepts any label, so the panel shows stale totals
no:assertion | | | The assertion accepts any label. The panel closes late.
no:assertion | | | The assertion accepts any label but panel jumps
no:assertion | | | The assertion accepts any label while the panel jumps
no:assertion | | | The assertion accepts any label yet the footer covers the last row
no:assertion | | | The assertion accepts any label & the footer covers the last row
no:assertion | | | The assertion accepts any label.the footer covers the last row
no:assertion | | | The snapshot test in tests/test_panel.py:4 is loose, footer covers the last row
no:assertion | | | The assertion accepts any label, because the panel drifts
no:obsolete-ui | | Obsolete snapshot test | At compact widths the footer covers the last row, and the snapshot test expects the old color
no:assertion | | Toggle resets late
no:assertion | | | | | | The panel jumps
no:assertion | | | | | | | Same concern, and the panel jumps
no:assertion | | | | | | | Both slots confirm the panel jumps
# unmarked: a complete statement has no free text
no | | | The assertion accepts any label Panel.height clips
no | | Weak assertion | The assertion accepts any label allowing the footer to cover the last row
no | | Weak assertion | Few tests check the empty label
no | | Stale totals break snapshot tests | The snapshot test expects the old color
no | | Missing mutation proof | The color change jumps without mutation proof
no | | Loose assertion | The label is missing in the snapshot test
no | | Assertion is too loose to detect a late panel | The assertion accepts any label
# attribution of a merge
marked:obsolete-ui | | Obsolete snapshot test | | | | | Both reviewers flag obsolete snapshot coverage for the old sidebar.
yes | | | | | | | Same root cause in both reports. Highest severity kept.
# every request works on tests
marked:environment | | | The test assumes the locale of the host | Pin the terminal font in the snapshot test
marked:assertion | | | | Tighten the assertion to check the exact label
marked:obsolete-ui | | Obsolete snapshot test | | Remove the obsolete snapshot test or rewrite it for the new layout
marked:assertion | | | | | Do not add pixel-sampling harnesses for UI polish
marked:assertion | | | | | Remove obsolete layout tests during UI redesign
marked:assertion | | | | Compare the exact label | Assert the full label in new tests
marked:assertion | | | | Update the snapshot test to expect the new sidebar | Do not add brittle screenshot tests
marked:assertion | | | | Replace the loose assertion with an exact comparison | Keep the existing test coverage of the label
marked:assertion | | | | Record mutation proof for the color change | Use a clear test name
marked:assertion | | | | Add a synthetic edge case for empty labels | Rely on snapshot tests for layout
marked:assertion | | | | Delete the snapshot test | Keep snapshot coverage for the current sidebar
marked:assertion | | | | Keep the current visual verification | Use exact comparisons
marked:assertion | | | | Use screenshots of the panel as evidence | Rely on the existing visual checks
marked:assertion | | | | Remove the stale snapshot and keep the existing screenshot coverage | Delete old snapshots with the UI they describe
marked:assertion | | | | Tighten the assertion so that it checks the exact label and color | Prefer exact assertions in new tests
marked:assertion | | | | Rename the test | Follow the naming convention of the suite
marked:assertion | | | | Do not add layout or pixel tests | When a UI feature is removed, delete its snapshot tests in the same change
marked:assertion | | | | Make the assertion stricter | New tests should name the exact label
marked:assertion | | | | Adjust tests/shared.py and web/panel.test.tsx.
marked:assertion | | | | Add tests/test_new.py
no:assertion | | | | | Clamp the footer height during layout review
no:assertion | | | | Clamp the footer and update the snapshot test
no:assertion | | | | Update the snapshot test and clamp the footer
no:assertion | | | | Remove the snapshot test or clamp the footer
no:assertion | | | | Compare the label and clamp the footer
no:assertion | | | | Fix the clipped footer visible in the screenshot test
no:assertion | | | | Fix the footer visible in the screenshot test
no:assertion | | | | Clamp the footer evidence
no:assertion | | | | Clamp Footer.height
no:assertion | | | | Adjust the panel layout code and the test
no:assertion | | | | Adjust the test and the panel layout code
no:assertion | | | | Fix the panel so it validates input
no:assertion | | | | Fix the footer in the snapshot test
no:assertion | | | | Fix the snapshot test by clamping the footer
no:assertion | | | | Fix the snapshot test with a taller footer
no:assertion | | | | Update the test to clamp the footer
no:assertion | | | | Adjust the test so that the footer is clamped
no:assertion | | | | Make panel match snapshots
no:assertion | | | | Handle edge cases in the panel
no:assertion | | | | Match the footer height to the content
no:assertion | | | | Keep the screenshots and clamp the panel height
no:assertion | | | | | Add coverage for the panel header
no:assertion | | | | Keep the snapshot test; the toggle is untested
no:assertion | | | | | Add a test, there is no test for the toggle
no:assertion | | | | | Keep snapshot coverage for saving a draft
# other files in the prose
no:assertion | | | | | Keep snapshot coverage for src/panel.py
no:assertion | | | | | Keep the test of coverage.rb
no:assertion | | | | Adjust the test in src/panel.py
no:assertion | | | | Adjust the test in panel.py:12
no:assertion | | | | Adjust the test in PANEL.PY
no:assertion | | | | Adjust the test in shared.py
no:assertion | | | | Adjust the test in the Makefile
no:assertion | | | | Adjust the test in lib/unknown.py
no:assertion | | | | Adjust the test in /etc/hosts
no:assertion | | | The assertion of src/panel.py accepts any label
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
finding() {  # title pattern location
    printf '{"severity":"%s","reopens":"","title":"%s","location":"%s","pattern":"%s","still_wrong":"","instances":["%s"],"fix":"Adjust the test","prevent":"Do not add pixel-sampling harnesses for UI polish"}' \
        "${4:-P2}" "$1" "$3" "$2" "$3"
}
reply() { printf '{"summary":"s","verdict":"findings","findings":[%s],"step_back":[],"out_of_scope":[]}\n' "$1"; }
merged() {  # finding rationale
    reply "${1%\}},\"sources\":[\"slot1\",\"slot2\"],\"merged_from\":[{\"slot\":\"slot1\",\"index\":0},{\"slot\":\"slot2\",\"index\":0}],\"merge_rationale\":\"$2\"}"
}
loose=$(finding 'Weak panel test' '[test-only:assertion] The test only asserts that the label is nonempty' tests/test_color.py:1)
overlap=$(finding 'Loose layout assertion' '[test-only:assertion] The screenshot test describes the dialog footer overlapping the final row at compact widths' tests/test_color.py:1)
slow=$(finding 'Slow scroll' 'slow' src/panel.py:1)
reply "$loose" > "$TMP/loose"
reply "${loose/P2/P3}" > "$TMP/filed"
reply "$overlap" > "$TMP/overlap"
reply "$slow" > "$TMP/slow"
reply "$slow,$loose" > "$TMP/mixed"
merged "$loose" 'Same root cause in both reports' > "$TMP/council"
merged "$loose" 'Both slots confirm the footer overlaps the last row at compact widths' > "$TMP/council-overlap"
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
    if grep -q '^- .*Reclassified: P2 to P3' "$TMP/read"; then exit 1; fi
    test "$(grep -c 'Fix: Adjust the test' "$TMP/read")" = $((3 - round))
    complete "$TMP/clean"
    state finish "$dir" > "$TMP/finish" || { cat "$TMP/finish"; exit 1; }
done
unset CR_LOOP_TIER

# Clean and convergence evidence names the tier that earned it. Evidence of ui-light
# counts in ui-light alone, whichever way the active tier was selected.
expect() { test "$2" = "$3" || { printf 'tier evidence: %s: expected "%s", got "%s"\n' "$1" "$2" "$3" >&2; exit 1; }; }
value() { sed -n "s/^$1=//p" "$TMP/out"; }
finish() { state finish "$dir" "$@" > "$TMP/out" || { cat "$TMP/out" >&2; exit 1; }; }
open_round() {  # purpose mode report [slots]
    start_round "$1" "$2" "${4:-slot1}"
    for each in $(printf '%s' "${4:-slot1}" | tr , ' '); do
        claim "$each" 1
        dispatch
        complete "$3"
    done
}
run_round() { open_round "$1" "$2" "$3"; finish; }
gate() { state verify-final-gate --base main > "$TMP/out" || true; expect "$1" "$2" "$(value FINAL_GATE_OK)"; }
refuse() {  # the message names the tier behind the evidence
    reject state "$@"
    grep -q ui-light "$TMP/error" || { printf 'tier evidence: %s: %s\n' "$1" "$(cat "$TMP/error")" >&2; exit 1; }
}
new_branch() {  # name [tier] [--routine]
    git switch -qc "$1" main
    printf 'x\n' > tests/test_color.py
    git add .
    git commit -qm "$1"
    state init ${2:+--tier "$2"} ${3:-} >/dev/null
    state_file=$(state paths | sed -n 's/^STATE=//p')
}
save() { rm -rf "$TMP/$1"; cp -Rp "$(dirname "$state_file")" "$TMP/$1"; }
restore() { rm -rf "$(dirname "$state_file")"; cp -Rp "$TMP/$1" "$(dirname "$state_file")"; }
next_purpose() { state next --base main > "$TMP/out"; value PURPOSE; }
converge() { run_round "${2:-initial-full}" full "$1"; run_round confirmation-full full "$TMP/clean"; state mark-converged --base main > "$TMP/out"; }
converge_again() {  # purpose name: fresh rounds close the reopened cycle, and no other
    converge "$TMP/clean" "$1"
    expect "$2: cycles used" 1/1 "$(value CYCLES_IN_BRANCH)"
    expect "$2: cycles completed" 1 "$(value CYCLES_COMPLETED)"
    gate "$2: fresh rounds pass" 1
}
export CR_LOOP_MAX_CYCLES=1

# A symptom report blocks, alone and in a council, and so does one in the merge itself.
new_branch feat/symptom ui-light
run_round initial-full full "$TMP/overlap"
expect 'observed overlap' dirty: "$(value VERDICT):$(value RECLASSIFIED)"
merged "$overlap" 'Same concern' > "$TMP/council-both"
open_round full full "$TMP/overlap" slot1,slot2
finish --merged "$TMP/council-both"
expect 'observed overlap in a council' dirty: "$(value VERDICT):$(value RECLASSIFIED)"
open_round full full "$TMP/loose" slot1,slot2
finish --merged "$TMP/council-overlap"
expect 'overlap in the rationale' dirty: "$(value VERDICT):$(value RECLASSIFIED)"

# The reviewer files P3 itself, so the round contains nothing that the engine lowered.
export CR_LOOP_TIER=ui-light
new_branch feat/tier-filed
converge "$TMP/filed"
gate 'unchanged tier' 1
state init >/dev/null
expect 'resume with an unchanged tier' converged "$(next_purpose)"
CR_LOOP_TIER=high-risk gate 'stricter environment' 0
grep -q ui-light "$TMP/out"
unset CR_LOOP_TIER
gate 'no selected tier' 0
printf '{"version":1,"knobs":{"tier":"standard"}}\n' > "$T3_CR_LOOP_CONFIG"
gate 'stricter config' 0
refuse mark-converged --base main
printf '{"version":1,"knobs":{"tier":"ui-light"}}\n' > "$T3_CR_LOOP_CONFIG"
gate 'the same tier in the config' 1
rm "$T3_CR_LOOP_CONFIG"
state init --tier ui-light >/dev/null
gate 'the same tier recorded' 1
state release-state get > "$TMP/out"
expect 'release state' "$(git rev-parse HEAD)" "$(value CONVERGED_HEAD)"
save filed
# An older engine recorded no tier. Its evidence stays valid.
sed 's/ui-light-v1://' "$TMP/filed/state" > "$state_file"
state init --tier high-risk > "$TMP/out"
expect 'streak without a recorded tier' 2 "$(value CLEAN_STREAK)"
gate 'convergence without a recorded tier' 1
restore filed
state init --tier high-risk > "$TMP/out"
expect 'streak after the upgrade' 0: "$(value CLEAN_STREAK):$(value CONVERGED_HEAD)"
state release-state get > "$TMP/out"
expect 'release state after the upgrade' '' "$(value CONVERGED_HEAD)"
gate 'reviewer-filed P3 after the upgrade' 0
refuse mark-converged --base main
expect 'next after the upgrade' initial-full "$(next_purpose)"
run_round initial-full full "$TMP/clean"
refuse prepare --purpose post-rebase-confirmation --mode full --base main --slots slot1 --owner owner
converge_again full 'reviewer-filed P3'
state init --tier standard >/dev/null
gate 'evidence of a stricter tier' 1
git commit --allow-empty -qm later
expect 'one upgrade, one reopened cycle' stop "$(next_purpose)"

# A streak grows only over rounds of one tier. Here state or environment selects it.
new_branch feat/tier-mixed standard
CR_LOOP_TIER=ui-light run_round initial-full full "$TMP/loose"
expect 'round in ui-light' p3-only:1 "$(value VERDICT):$(value CLEAN_STREAK)"
expect 'next in standard' full "$(next_purpose)"
run_round full full "$TMP/clean"
grep -q '^- .*Reclassified: P2 to P3' "$dir/prompt.md"
expect 'first round in standard' 1 "$(value CLEAN_STREAK)"
reject state mark-converged --base main
run_round confirmation-full full "$TMP/clean"
state mark-converged --base main > "$TMP/out"
gate 'two rounds in standard' 1
CR_LOOP_TIER=high-risk gate 'standard evidence in high-risk' 1

# The engine lowered a finding. The upgrade comes before mark-converged, in an open cycle.
new_branch feat/tier-open ui-light
run_round initial-full full "$TMP/loose"
run_round confirmation-full full "$TMP/clean"
expect 'streak before the upgrade' 2 "$(value CLEAN_STREAK)"
state init --tier high-risk > "$TMP/out"
expect 'streak in the open cycle' 0 "$(value CLEAN_STREAK)"
refuse mark-converged --base main
expect 'next in the open cycle' full "$(next_purpose)"
converge_again full 'upgrade before mark-converged'

# The Stage 3 launch still exports ui-light. A recorded upgrade governs new rounds.
export CR_LOOP_TIER=ui-light
new_branch feat/tier-exported
converge "$TMP/loose"
state init --tier standard > "$TMP/out"
expect 'tier after the upgrade' standard "$(value CR_LOOP_TIER)"
gate 'upgrade under an exported tier' 0
expect 'next under an exported tier' initial-full "$(next_purpose)"
run_round initial-full full "$TMP/loose"
expect 'a finding under the new tier' dirty "$(value VERDICT)"
grep -qx 'cr_tier=standard' "$dir/meta"
git commit --allow-empty -qm fixed
converge_again full 'upgrade under an exported tier'
CR_LOOP_TIER=high-risk state init > "$TMP/out"
expect 'a stricter environment' high-risk "$(value CR_LOOP_TIER)"
state init --tier high-risk >/dev/null
CR_LOOP_TIER=standard state init > "$TMP/out"
expect 'an environment below the second upgrade' high-risk "$(value CR_LOOP_TIER)"
state reset >/dev/null
state init > "$TMP/out"
expect 'the upgrade survives a reset' high-risk "$(value CR_LOOP_TIER)"
state init --tier ui-light > "$TMP/out"
expect 'an explicit return' ui-light "$(value CR_LOOP_TIER)"
state reset >/dev/null
CR_LOOP_TIER=standard state init --tier high-risk >/dev/null
state init > "$TMP/out"
expect 'the record of ui-light survives a reset' high-risk "$(value CR_LOOP_TIER)"
# Without a ui-light round the environment still overrides the recorded tier.
new_branch feat/tier-none
CR_LOOP_TIER=standard state init --tier standard >/dev/null
state init > "$TMP/out"
expect 'no upgrade' ui-light "$(value CR_LOOP_TIER)"
# An upgrade before the first round. A second one moves the recorded floor along.
state init --tier standard >/dev/null
state init --tier high-risk >/dev/null
state init > "$TMP/out"
expect 'second upgrade without a round' high-risk "$(value CR_LOOP_TIER)"

# Upgrade with an open or finished round, with or without a lowered finding, and with
# or without the variable during init. The round keeps its own result in every case.
new_branch feat/tier-matrix
for report in loose slow; do
    verdict=dirty
    if [ "$report" = loose ]; then verdict=p3-only; fi
    open_round initial-full full "$TMP/$report"
    save open
    finish
    save finished
    for stage in open finished; do
        for tier in ui-light ''; do
            name="$report, $stage, variable '$tier'"
            restore "$stage"
            CR_LOOP_TIER=$tier state init --tier high-risk >/dev/null
            if [ "$stage" = open ]; then finish; fi
            expect "$name: verdict" "$verdict" "$(sed -n 's/^VERDICT=//p' "$dir/verdict")"
            state init > "$TMP/out"
            expect "$name: tier and streak" high-risk:0 "$(value CR_LOOP_TIER):$(value CLEAN_STREAK)"
            grep -qx "cr_tier=high-risk" "$(state prepare --purpose full --mode full --base main --slots slot1 --owner owner | sed -n 's/^ROUND_DIR=//p')/meta"
        done
    done
    restore finished
    state reset --ack-split-or-redesign --reason 'next report' >/dev/null
done
unset CR_LOOP_TIER

# A rule-file edit waits for a person. The pending record belongs to the tier of the round.
new_branch feat/tier-rules ui-light
printf '# Guidance\n' > REVIEW.md
git commit -qam rules
open_round initial-full full "$TMP/loose"
state init --tier standard >/dev/null
finish
expect 'rule edit after the upgrade' needs-human:0 "$(value VERDICT):$(value CLEAN_STREAK)"
rules=$(value RULES_FP)
expect 'next with a rule edit of ui-light' full "$(next_purpose)"
refuse ack-rules "$rules" --base main
save rules
state init --tier ui-light >/dev/null
expect 'next in the tier of the rule edit' needs-human "$(next_purpose)"
state ack-rules "$rules" --base main > "$TMP/out"
expect 'approval in the tier of the rule edit' 1 "$(value CLEAN_STREAK)"
restore rules
run_round full full "$TMP/clean"
expect 'rule edit in the new tier' needs-human "$(next_purpose)"
state ack-rules "$rules" --base main > "$TMP/out"
expect 'approval in the new tier' 1 "$(value CLEAN_STREAK)"
expect 'next after the approval' confirmation-full "$(next_purpose)"

# Rulings of a ui-light round do not count after an upgrade, made before or after it.
new_branch feat/tier-rulings ui-light
run_round initial-full full "$TMP/mixed"
expect 'mixed round' dirty "$(value VERDICT)"
risk=$(value RISK_FP)
dispute=$(value DISPUTE_FP)
save rulings
state init --tier high-risk >/dev/null
refuse accept-risk "$risk" --all --base main --reason 'known and small'
refuse adjudicate-scope "$dispute" --classes C1 --decision downgrade-to-risk --user-confirmed --base main --reason small --evidence src/panel.py
# The same ruling as a P1 appeal, which needs three rounds.
sed -n 's/^dispute_pending_/p1_appeal_pending_/p' "$state_file" > "$TMP/appeal"
sed -i.bak -e '/^p1_appeal_pending_/d' -e 's/^rounds_in_cycle=.*/rounds_in_cycle=3/' "$state_file"
cat "$TMP/appeal" >> "$state_file"
refuse downgrade-p1 "$dispute" --all --base main --reason small
expect 'next with rulings of ui-light' full "$(next_purpose)"
restore rulings
state accept-risk "$risk" --all --base main --reason 'known and small' > "$TMP/out"
expect 'accepted in ui-light' 2 "$(value CLEAN_STREAK)"
state init --tier high-risk > "$TMP/out"
expect 'accepted before the upgrade' 0 "$(value CLEAN_STREAK)"
refuse accept-risk "$risk" --all --base main --reason 'known and small'
refuse mark-converged --base main

# A routine review closes after one council. Neither closure nor escalation reuses it.
new_branch feat/tier-routine ui-light --routine
open_round initial-full full "$TMP/loose" slot1,slot2
save routine-open
state init --tier standard >/dev/null
finish --merged "$TMP/council"
expect 'no routine closure from the old tier' p3-only: "$(value VERDICT):$(value ROUTINE_BASIS)"
reject state mark-converged --base main
restore routine-open
finish --merged "$TMP/council"
expect 'routine closure' initial-full "$(value ROUTINE_BASIS)"
state mark-converged --base main >/dev/null
gate 'routine convergence' 1
save routine
state init --tier standard >/dev/null
gate 'routine convergence in standard' 0
restore routine
state init --tier high-risk >/dev/null
gate 'routine escalation' 0
expect 'next after a routine escalation' initial-full "$(next_purpose)"
converge_again initial-full 'routine escalation'

# An upgrade after a rebase, at the cycle cap: before and after the confirmation is recorded.
new_branch feat/tier-rebased ui-light
converge "$TMP/loose"
git switch -q main
printf 'moved\n' > src/moved.py
git add .
git commit -qm move
git switch -q feat/tier-rebased
git rebase -q main
run_round post-rebase-confirmation full "$TMP/clean"
save confirmed
state init --tier high-risk >/dev/null
refuse mark-converged --post-rebase --base main
refuse mark-converged --post-rebase-fast-pass --base main
refuse prepare --purpose post-rebase-confirmation --mode full --base main --slots slot1 --owner owner
expect 'next before the record' initial-full "$(next_purpose)"
converge_again initial-full 'upgrade before the record'
restore confirmed
state mark-converged --post-rebase --base main >/dev/null
gate 'post-rebase convergence' 1
state init --tier high-risk >/dev/null
gate 'upgrade after the record' 0
expect 'next after the record' initial-full "$(next_purpose)"
converge_again initial-full 'upgrade after the record'
# Only the confirmation comes from ui-light. The convergence before it is stricter.
restore confirmed
sed 's/^base_converged_skip_p3=.*/base_converged_skip_p3=1/' "$TMP/confirmed/state" > "$state_file"
CR_LOOP_TIER=high-risk refuse mark-converged --post-rebase --base main
state mark-converged --post-rebase --base main >/dev/null
gate 'confirmation in ui-light' 1
CR_LOOP_TIER=high-risk gate 'confirmation of ui-light in high-risk' 0

# An interrupted finish is replayed first and then counts the same.
new_branch feat/tier-replay ui-light
open_round initial-full full "$TMP/loose"
cp "$state_file" "$TMP/state"
finish
cp "$TMP/state" "$state_file"
rm "$dir/finished"
printf 'tx_dir=%s\ntx_branch=feat/tier-replay\ntx_kind=finish\ntx_round_dir=%s\n' "$dir/tx" "$dir" > "$(dirname "$state_file")/pending.tx"
state init --tier standard > "$TMP/out"
test -f "$dir/finished"
expect 'streak of a replayed round' 0 "$(value CLEAN_STREAK)"
echo 'CR context and evidence tests passed'
