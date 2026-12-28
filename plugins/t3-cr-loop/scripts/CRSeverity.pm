package CRSeverity;

# Decides which P2 findings of a ui-light round concern tests alone.
#
# The marker [test-only:<kind>] at the start of `pattern` is the reviewer's claim, and
# the engine trusts it. It checks only facts and one fixed list: a valid kind, no P0 or
# P1 in the round, tracked test files as the only locations, no other file in any field,
# no second marker, no hit in @CONTRADICTION, and no title and pattern that speak of
# another kind alone (%CUE). It does not judge sentences. A marked finding that describes
# a fault in other words is therefore lowered. It stays visible through RECLASSIFIED, the
# ledger and the report. This boundary is decided: do not extend a list for a single
# wording. Without the marker only the complete statements in @UNMARKED qualify.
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
    # observed interface symptom, frozen and not complete
    qr/\b(?:overlap\w*|clip(?:s|ped|ping)|unreadable|illegible|flicker\w*|misalign\w*|ignor(?:es|ed|ing)|invisible|does(?: not|n't) respond|renders? nothing)\b/i,
    # core domains and coverage gaps keep the ordinary rule
    qr/\b(?:sav(?:e|es|ed|ing)|persist\w*|sync|syncs|synced|syncing|synchroni\w*|databases?|auth|authenticat\w*|authori[sz]ation|login|recurr\w*|concurren\w*|migrat\w*|payments?|api)\b/i,
    qr/\b(?:untested|uncovered|unverified|not (?:tested|covered|verified))\b/i,
    qr/\b(?:no|missing|lacks?|absent|without) (?!(?:$SYNTHETIC|mutation)\b)(?:\w+ )?tests? (?:for|covers?|verif\w+|exercises?|checks?|proves?)\b(?!$NEAR{0,20}\b$SYNTHETIC\b)/i,
);
my $UI     = qr/(?:snapshot|screenshot|layout|pixel|visual|unit|ui|edge|regression|test)/i;
my $BREAK  = qr/[;:!?\n\x{2013}\x{2014}]|\.(?!\d)|\s-+\s/;
my $MERGED = qr/(?:the )?(?:same (?:concern|root cause|finding|class)|highest severity(?: is)? kept)(?: in (?:both|all) (?:reports|slots))?/i;

# The last fixed contradiction. For each kind: words that support its marker, and phrases
# that speak of no other kind. Title and pattern contradict the marker if they contain
# such a phrase of another kind and no word of the marked one. Single common words
# ("any", "name", "style") support a marker but never contradict one.
my %CUE = (
    'assertion'      => [qr/\b(?:assert\w*|weak|loose|lax|vague|imprecise|permissive|lenient|brittle|broad|strict|only|any|not (?:specific|precise|exact))\b/i,
                         qr/\b(?:(?:weak|loose|permissive) assertions?|assertions? (?:accepts?|(?:is|are) too))\b/i],
    'style'          => [qr/\b(?:nam(?:es?|ed|ing)|style|formatting|unclear|misleading|inconsistent|duplicated?)\b/i,
                         qr/\b(?:unclear|misleading|inconsistent) test (?:names?|naming)\b/i],
    'synthetic-edge' => [qr/\b(?:synthetic|contrived|artificial|hypothetical|edge (?:cases?|tests?))\b/i,
                         qr/\b(?:synthetic|contrived) (?:edge )?(?:cases?|tests?)\b/i],
    'environment'    => [qr/\b(?:environment|locale|time ?zone|terminal|shell|screen size|fonts?|hosts?|machine|platform|clock)\b/i,
                         qr/\b(?:depends? on|relies on|assumes?) (?:the|a) (?:narrow environment|locale|time ?zone|screen size)\b/i],
    'mutation'       => [qr/\bmutation\b/i, qr/\bmutation (?:proof|tests?|testing)\b/i],
    'obsolete-ui'    => [qr/\b(?:obsolete|outdated|stale|leftover|former|old|previous|removed|redesigned|retired)\b/i,
                         qr/\bobsolete (?:snapshot|screenshot|layout) tests?\b|\btests? (?:still )?expects? the removed\b/i],
);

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

sub names_another_kind {
    my ($kind, $text) = @_;
    return $text !~ $CUE{$kind}[0] && grep { $_ ne $kind && $text =~ $CUE{$_}[1] } keys %CUE;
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
    return 0 if defined $kind && !$CUE{$kind};
    for my $prose (values %text) {
        $prose =~ s/$NEUTRAL/;/g;
        $prose =~ s/\b(?:wrong|incorrect|broken)(?= (?:[\w'-]+ ){1,6}$PASSES)/other/gi;
        return 0 if $prose =~ /\[test-only/i || names_other_file($tree, $prose) || grep { $prose =~ $_ } @CONTRADICTION;
        $prose =~ s/["`\x{201c}\x{201d}]//g;  # quotes carry no meaning
    }
    return !names_another_kind($kind, "$text{title}\n$text{pattern}") if defined $kind;
    return qualifies_unmarked(\%text);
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
