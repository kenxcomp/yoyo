package CRSeverity;

# Decides which P2 findings of a ui-light round concern tests alone.
#
# The marker [test-only:<kind>] at the start of `pattern` is the reviewer's claim.
# The engine does not guess what prose means. It checks facts: no P0 or P1, tracked
# test files only, no other file and no known contradiction in any field, and text
# about tests throughout. Without the marker only the complete statements in
# @UNMARKED qualify; they contain no free text. Every other wording keeps P2. That
# is the policy, not a gap: do not extend the lists for single wordings.
use strict;
use warnings;
use Encode ();

my @FIELDS = qw(title pattern still_wrong fix prevent merge_rationale);

# What a weak test would let pass is a hypothesis and no observation.
my $PASSES  = qr/(?:would|could|might) (?:still |also )?(?:pass|go unnoticed|be accepted|slip through)\b/i;

# Facts that contradict "tests alone": external targets, real data, damage, product
# defects, core domains. Neutral phrases are removed first.
my $NEUTRAL = qr/\b(?:there (?:is|are) )?(?:(?:no|without an?) production (?:defect|impact|change)s?|production behavior is correct)\b/i;
my $NEAR = qr/(?:[^.;!?\n]|\.(?=\w))/;  # same sentence, dots inside file names do not end it
my $SYNTHETIC = qr/(?:synthetic|contrived|artificial|hypothetical)/i;
my @CONTRADICTION = (
    qr{://|\bwww\.|\blocalhost\b|\$\{?HOME\b|~/|\b(?:external|remote)\b}i,
    qr/\bproduction\b/i,
    qr/\b(?:real|actual|live|users?|user'?s'?|customers?|personal|private|hosts?|host's)\b$NEAR{0,40}\b(?:data|records?|files?|stores?|storage|home|director(?:y|ies)|accounts?|config\w*|settings|databases?|calendars?|systems?)\b/i,
    # what the test or the product does, not what the fix asks for
    qr/\b(?:deletes|deleted|deleting|erases|erased|erasing|wipes|wiped|wiping|clears|cleared|clearing|overwrites|overwritten|overwriting|truncates|truncated|drops|dropped|dropping|writes|written|writing|modifies|modified|uploads|uploaded|sends|sent|publishes|published|destroys|destroyed|kills|killed)\b/i,
    qr/\b(?:can|could|may|might|will|would) (?:delete|erase|wipe|clear|overwrite|truncate|drop|write|modify|upload|send|publish|destroy|kill)\b/i,
    qr/\b(?:los(?:s|es|t|ing)|corrupt\w*|damag\w*|leak\w*|expos(?:e|es|ed|ing|ure)|crash\w*|deadlock\w*|hangs|hung|freez\w*|frozen|race conditions?|data races?)\b/i,
    qr/\b(?:secur\w*|insecure|vulnerab\w*|credentials?|passwords?|secrets?|(?:access|auth|session|bearer) tokens?|privacy|unauthori[sz]ed|injection)\b/i,
    qr/\b(?:defects?|bugs?|broken|wrong\w*|incorrect\w*|erroneous\w*|malfunction\w*|regressed|disappear\w*|unusable|unresponsive|fails to)\b/i,
    # observed interface symptom: a check behind the marker, frozen and not complete
    qr/\b(?:overlap\w*|clip(?:s|ped|ping)|unreadable|illegible|flicker\w*|misalign\w*|ignor(?:es|ed|ing)|invisible|does(?: not|n't) respond|renders? nothing)\b/i,
    # core domains and coverage gaps keep the ordinary rule
    qr/\b(?:sav(?:e|es|ed|ing)|persist\w*|sync|syncs|synced|syncing|synchroni\w*|databases?|auth|authenticat\w*|authori[sz]ation|login|recurr\w*|concurren\w*|migrat\w*|payments?|api)\b/i,
    qr/\b(?:untested|uncovered|unverified|not (?:tested|covered|verified))\b/i,
    qr/\b(?:no|missing|lacks?|absent|without) (?!(?:$SYNTHETIC|mutation)\b)(?:\w+ )?tests? (?:for|covers?|verif\w+|exercises?|checks?|proves?)\b(?!$NEAR{0,20}\b$SYNTHETIC\b)/i,
);
my $UI    = qr/(?:snapshot|screenshot|layout|pixel|visual|unit|ui|edge|regression|test)/i;
my $TEST  = qr/\b(?:tests?(?:_\w+)?|(?-i:test[A-Z]\w*|[A-Z]\w*Tests|assert[A-Z_]\w*|XCTAssert\w*)|testfile|assert(?:s|ions?)?|snapshots?|screenshots?|expectations?|harness(?:es)?|suites?|mutation (?:proof|tests?|testing|cycles?|evidence)|visual (?:checks?|evidence|verification|comparisons?))\b/i;
my $TOPIC = qr/$TEST|\b(?:no|missing|lacks?|without)(?: an?)? (?:$SYNTHETIC )?edge cases?\b/i;
my $BREAK = qr/[;:!?\n\x{2013}\x{2014}]|\.(?!\d)|\s-+\s/;
my $JOIN  = qr/,(?! so\b)|[()&]|\b(?:and|but|so(?! (?:[\w'-]+ ){1,8}$PASSES)|while|yet|as(?! evidence)|because|although|though|whereas|since|until|once)\b/i;
my $ENV   = qr/\b(?:environment|locale|time ?zone|terminal|shell|screen size|fonts?|hosts?|machine|platform|clock)\b/i;

# Words that state a concern of the kind, in a clause about a test.
my %CUE = (
    'assertion'      => qr/\b(?:weak|loose|lax|vague|imprecise|permissive|lenient|brittle|broad|strict|only|any|not (?:specific|precise|exact))\b/i,
    'style'          => qr/\b(?:nam(?:es?|ed|ing)|style|formatting|unclear|misleading|inconsistent|duplicated?)\b/i,
    'synthetic-edge' => qr/\b(?:synthetic|contrived|artificial|hypothetical|edge (?:cases?|tests?))\b/i,
    'environment'    => $ENV,
    'mutation'       => qr/\bmutation\b/i,
    'obsolete-ui'    => qr/\b(?:obsolete|outdated|stale|leftover|former|old|previous|removed|redesigned|retired)\b/i,
);

# A clause without a test term goes on with the statement before it if it has no
# subject of its own: a noun phrase, what the test does, or subordinate text.
my $DET   = qr/(?:an?|the|this|these|its|each|all|both|no)/i;
my $PREP  = qr/(?:of|in|on|for|from|at|with|under|to)/i;
my $NOUN  = qr/(?:$DET )?(?:(?:same|exact|old|new|compact|current|first|last|full) )*(?:[\w'%-]+(?<!s) (?!\w*(?:s|ed)\b))?[\w'%-]+/i;
my $NOUNS = qr/(?:$PREP )?$NOUN(?: $PREP $NOUN)*/;
my $DOES  = qr/(?:(?:it|they) )?(?:(?:still|only|also|never|not|does|do) )*(?:(?:check|compare|assert|expect|accept|describe|reference|assume|depend|use|match|read|pin)s?|relies|rely|too|$CUE{assertion})\b.*/i;
my $GOES_ON = qr/\A(?:$NOUNS|$DOES|(?:that|which|when|if|or|not) .*)\z/i;
my $MERGED  = qr/(?:the )?(?:same (?:concern|root cause|finding|class)|highest severity(?: is)? kept)(?: in (?:both|all) (?:reports|slots))?/i;

# Requests: verb, object, then the rest from the first of these words on.
my $REST     = qr/(?:to|as|for|in|on|of|from|with|by|via|through|during|after|before|within|under|when|if|that|which|visible|shown|should|must|can|matche?s?|pass(?:es)?|needs?)/i;
my $ABOUT    = qr/(?: (?:cases?|files?|functions?|methods?|names?|naming|style|code|data|setup|fixtures?|helpers?|coverage|stricter|strict|exact|precise|only|instead|first|\w+ly))*/i;
my $CHECKING = qr/(?:compar|assert|expect|check|match|describ|reflect|us|requir|includ|cover|verif|nam|follow|accept|reject|keep)(?:e|y|ing)?/i;
my $COMPARES = qr/\A(?:(?:do not )?(?:compare|assert|expect) |(?:that )?(?:it|they) $CHECKING?s?\b|check .* in .*$TEST|(?:pin|set|mock|stub) .*$ENV(?: \w+)? (?:in|for) .*$TEST)/i;
my $ON_TEST  = qr/(?:(?:$TEST|\b(?:exact comparisons?|naming (?:conventions?|style)))$ABOUT|\A\w+ (?:it|them)|\A(?:do not )?(?:add|write) .*$CUE{'synthetic-edge'})\z/i;
# The rest must not turn to something else: "to clamp", "by clamping", "with a taller footer".
my $ELSEWHERE = qr/\bto (?!$DET\b|exact\b|$TEST|$CHECKING\b)|\b(?:by|via|through|after|before) (?!$CHECKING\b)\w+ing\b|\bwith\b(?!.*(?:$TEST|\b(?:compar\w+|checks?|exact)\b))/i;

# Complete statements for findings without the marker. No free text, closed nouns.
my $A_TEST = qr/(?:(?:the|a|same) )*(?:(?:panel|$UI) )?(?:tests?|assertions?|snapshots?|screenshots?)/;
my $VALUE  = qr/(?:(?:non)?empty )?(?:label|text|value)/;
my $POOR   = qr/(?:weak|loose|permissive|brittle|obsolete|outdated|stale)/;
my @UNMARKED = (
    qr/(?:the )?$POOR $A_TEST(?: (?:in $A_TEST|on the $VALUE))?/,
    qr/$A_TEST (?:is|are|remains?)(?: still)?(?: too)? $POOR/,
    qr/$A_TEST accepts? any $VALUE/,
    qr/unclear test names?|test (?:names?|naming) (?:does|do) not follow the suite style/,
    qr/(?:no|missing) (?:synthetic|contrived) (?:edge )?(?:test|case)s?|no test for a (?:synthetic|contrived) $VALUE/,
    qr/$A_TEST assumes? (?:a narrow environment|the (?:locale|time zone|screen size) of the host)/,
    qr/(?:no|missing) mutation proof(?: for the (?:color|style|copy|layout) change)?/,
    qr/$A_TEST(?: still)? expects? the (?:old|removed) (?:sidebar )?layout/,
);
my $UNMARKED_REQUEST = qr/(?:adjust|review|update|fix|tighten|rename|rewrite|delete|remove) $A_TEST/;

sub trimmed { return grep { length } map { join ' ', split } @_ }

sub qualifies_unmarked {
    my ($text) = @_;
    for my $field (@FIELDS) {
        my $concern = $field =~ /\A(?:title|pattern)\z/;
        my $forms = join '|', @UNMARKED, $concern ? () : ($UNMARKED_REQUEST, "$MERGED(?: in $A_TEST)?");
        my @statements = trimmed(split /$BREAK|[,()]/, lc $text->{$field});
        return 0 if $concern && !@statements || grep { !/\A(?:$forms)\z/ } @statements;
    }
    return 1;
}

# Is every sentence about a test, without a second statement about something else?
sub about_tests {
    my ($text) = @_;
    for my $sentence (trimmed(split $BREAK, $text)) {
        my @clauses = grep { !/\A$MERGED\z/ } trimmed(split $JOIN, $sentence);
        return 0 if @clauses && $sentence !~ $TOPIC || grep { $_ !~ $TOPIC && $_ !~ $GOES_ON } @clauses;
    }
    return 1;
}

# Does every request have a test as its object, or state what a test compares?
sub requests_on_tests {
    my ($text) = @_;
    $text =~ s/\b(rel(?:y|ies)|depends?) on\b/$1/gi;
    $text =~ s/\b(?:$UI(?:,| and| or) (?=$UI )|$ENV and (?=(?:the )?$ENV))//gi;
    for my $sentence (trimmed(split $BREAK, $text)) {
        my $open = 0;  # may a noun phrase go on with the request before it?
        for my $clause (trimmed(split /$JOIN|\b(?:or|then)\b/, $sentence)) {
            next if $clause =~ /\A(?:when|if|whenever) /i || $open && $clause =~ /\A$NOUNS\z/;
            my ($object, $rest) = $clause =~ /\A(.+?)(?: (?=$REST\b)(.*))?\z/;
            $rest //= '';
            my $compares = $clause =~ $COMPARES;
            return 0 unless $compares || $object =~ $ON_TEST;
            return 0 if $rest =~ $ELSEWHERE && $clause !~ /\A(?:(?:delete|remove|retire) .*|\w+ (?:XCT)?assert[A-Z_]\w*) with\b/i;
            $open = $compares || length $rest;
        }
    }
    return 1;
}

sub test_file {
    my ($path) = @_;
    my ($dir, $name) = $path =~ m{\A(?:(.*)/)?([^/]+)\z}s or return 0;
    return 0 if $path =~ m{(?:\A|/)\.}                       # .github, .eslintrc, ...
        || $name =~ /\.(?:md|markdown|mdx|lock|lockb|gradle|kts|cmake|mk|bzl|bazel|pbxproj|xcconfig|xcscheme|xctestplan|resolved|gemspec|csproj|sln)\z/i
        || $name =~ /\A(?:package(?:-lock)?\.json|npm-shrinkwrap\.json|pnpm-(?:lock|workspace)\.yaml|tsconfig.*\.json|(?:cargo|pyproject|tox|pytest|setup|gradle|deno|bunfig)\.(?:toml|ini|cfg|py|properties|json)|requirements.*\.txt|pipfile|gemfile|podfile|rakefile|go\.(?:mod|sum|work)|composer\.json|package\.swift|pom\.xml|project\.ya?ml|makefile|justfile|cmakelists\.txt|dockerfile.*|docker-compose.*|build|workspace|jenkinsfile|azure-pipelines.*|noxfile\.py)\z/i
        || $name =~ /\.config\.[a-z]+\z/i;
    return 1 if grep { /\A(?:tests?|__tests__|Tests|[A-Z].*Tests)\z/ } split m{/}, $dir // '';
    return $name =~ /\A(?:test_.*\.py|.*_test\.(?:py|go)|test-.*\.(?:sh|py|mjs)|.*\.(?:test|spec)\.(?:[jt]sx?|[mc]js)|.*Tests\.swift)\z/s ? 1 : 0;
}

# Every path of the reviewed commit, not only the changed ones.
sub reviewed_tree {
    my ($root, $commit) = @_;
    open(my $git, '-|', 'git', '-C', $root, 'ls-tree', '-r', '-z', '--full-tree', $commit)
        or die "cannot start git ls-tree\n";
    binmode $git;
    my $raw = do { local $/; <$git> };
    close $git or die "cannot read the reviewed tree\n";
    my %tree = (test => {}, other => [], dir => {});
    for my $entry (split /\0/, $raw // '') {
        my ($mode, $path) = $entry =~ /\A(\d+) [a-z]+ [0-9a-f]+\t(.+)\z/s or die "unexpected git ls-tree output\n";
        $path = Encode::decode('UTF-8', $path);
        if ($mode =~ /\A100/ && test_file($path)) { $tree{test}{$path} = 1; }
        else { push @{$tree{other}}, $path; }
        while ($path =~ s{/[^/]*\z}{}s) { $tree{dir}{$path} = 1; }
    }
    return \%tree;
}

# Does the text name anything but test files? Compare names without case.
sub names_other_file {
    my ($tree, $text) = @_;
    my ($before, $after) = (qr{(?<![A-Za-z0-9_.-])}, qr{(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])});
    # A full path to a test file is unambiguous, even if its base name is not.
    for my $path (sort { length $b <=> length $a } grep { index($text, $_) >= 0 } keys %{$tree->{test}}) {
        $text =~ s{(?<![A-Za-z0-9_./~-])(?:\./)?\Q$path\E$after}{ }g;
    }
    my $folded = lc $text;
    for my $path (@{$tree->{other}}) {
        my ($name) = $path =~ m{([^/]+)\z};
        for my $known (lc $path, $name =~ /.\.[^.]+\z/ ? lc $name : ()) {
            return 1 if index($folded, $known) >= 0 && $folded =~ /$before\Q$known\E$after/;
        }
    }
    # What still looks like a path must lie in a tracked test directory.
    while ($text =~ m{([^\s"'`()\[\]<>,;]*/[^\s"'`()\[\]<>,;]*)}g) {
        (my $path = $1) =~ s{[.:!?]+\z}{};
        next if $path =~ m{\A(?:and/or|either/or|[0-9]+/[0-9]+)\z}i;
        $path =~ s{\A\./}{};
        $path =~ s{(?::\d+(?:[-:]\d+)?)\z}{};
        my $dir = $path =~ m{\A(.+)/[^/]*\z}s ? $1 : '';
        return 1 unless $tree->{dir}{$dir} && test_file("$dir/" . ($path =~ m{([^/]+)\z} ? $1 : 'file'));
    }
    return 0;
}

sub concerns_tests_alone {
    my ($tree, $finding) = @_;
    for my $reference ($finding->{location}, @{$finding->{instances}}) {
        return 0 unless $reference =~ m{\A(?:\./)?(.+?)(?::\d+(?:-\d+|:\d+)?)?\z} && $tree->{test}{$1};
    }
    my %text = map { ($_ => $finding->{$_} // '') } @FIELDS;
    my $kind = $text{pattern} =~ s/\A\s*\[test-only:([^\]]*)\]// ? $1 : undef;
    for my $prose (values %text) {
        $prose =~ s/$NEUTRAL/;/g;
        $prose =~ s/\b(?:wrong|incorrect|broken)(?= (?:[\w'-]+ ){1,6}$PASSES)/other/gi;
        return 0 if $prose =~ /\[test-only/i || names_other_file($tree, $prose) || grep { $prose =~ $_ } @CONTRADICTION;
        # The file check has passed, so a path stands for its test. Quotes carry no meaning.
        $prose =~ s/["`\x{201c}\x{201d}]//g;
        $prose =~ s{(?<!\S)(?:\./)?([^\s,;()\x{2013}\x{2014}]+\.[a-z]\w*)(?::\d+(?:[-:]\d+)?)?}{test_file($1) ? 'testfile' : $&}ge;
    }
    return qualifies_unmarked(\%text) unless defined $kind;
    return 0 unless $CUE{$kind} && grep { $_ =~ $TEST && $_ =~ $CUE{$kind} } map { split $JOIN } @text{qw(title pattern)};
    return 0 if grep { !about_tests($_) } @text{qw(title pattern still_wrong merge_rationale)};
    return !grep { !requests_on_tests($_) } @text{qw(fix prevent)};
}

# contributors->[i] holds the slot findings behind merged->[i], reported holds
# every finding of every valid slot. Dies if Git cannot supply the evidence.
sub test_only_indices {
    my (%round) = @_;
    my @merged = @{$round{merged} || []};
    return if grep { $_->{severity} =~ /\AP[01]\z/ } @merged, @{$round{reported}};
    my @candidates = grep { $merged[$_]{severity} eq 'P2' } 0 .. $#merged;
    return unless @candidates;
    my $tree = reviewed_tree(@round{qw(root commit)});
    return grep {
        my $index = $_;
        !grep { !concerns_tests_alone($tree, $_) } $merged[$index], @{$round{contributors}[$index]};
    } @candidates;
}

1;
