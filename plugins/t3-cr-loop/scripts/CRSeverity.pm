package CRSeverity;

# Decides which P2 findings of a ui-light round concern tests alone. `finish`
# calls it after the evidence is bound. It only returns indices.
#
# A wrong "yes" hides a real defect, a wrong "no" costs one ordinary P2. So a
# finding needs positive evidence, and any doubt keeps the reviewer's severity.
use strict;
use warnings;
use Encode ();

# Same sentence. The dots inside file names do not end one.
my $NEAR = qr/(?:[^.;!?\n]|\.(?=\w))/;

my $WEAK      = qr/(?:weak|loose|lax|vague|imprecise|permissive|lenient|brittle|strict|broad)/i;
my $SYNTHETIC = qr/(?:synthetic|contrived|artificial|hypothetical)/i;
my $ABSENT    = qr/(?:no|missing|lacks?|absent|without)/i;
my $UI_TEST   = qr/(?:snapshot|layout|pixel|screenshot)/i;
my $OBSOLETE  = qr/(?:obsolete|outdated|stale|leftover|removed|redesigned|retired|former|old|previous)/i;
my $NAMING    = qr/tests? (?:(?:case|file|function|method) )?(?:names?|naming|style|formatting)/i;

# Formal concerns by kind. An unknown wording is no concern.
my %CONCERN = (
    'assertion' => [
        qr/\b$WEAK\b$NEAR{0,20}\bassertions?\b/i,
        qr/\bassertions?\b$NEAR{0,30}\b(?:(?:is|are|(?<!not )too|overly) $WEAK|not (?:strict|specific|precise)|accepts? any)\b/i,
    ],
    'style' => [
        qr/\b(?:unclear|vague|misleading|inconsistent|confusing)\b$NEAR{0,20}\b$NAMING\b/i,
        qr/\b$NAMING\b$NEAR{0,20}\b(?:does not follow|do not follow|violates?|differs?|(?:is|are) (?:unclear|vague|misleading|inconsistent|confusing))\b/i,
    ],
    'synthetic-edge' => [
        qr/\b$ABSENT\b$NEAR{0,20}\b$SYNTHETIC\b$NEAR{0,30}\btests?\b/i,
        qr/\b$ABSENT tests?\b$NEAR{0,20}\b$SYNTHETIC\b/i,
    ],
    'environment' => [
        qr/\btests?\b$NEAR{0,20}\b(?:assumes?|depends? on|relies on|rely on)\b$NEAR{0,30}\b(?:environment|locale|time ?zone|terminal|shell|screen size|fonts?)\b/i,
    ],
    'mutation' => [
        qr/\b$ABSENT\b$NEAR{0,20}\bmutation (?:proof|testing|tests?|cycles?|evidence)\b/i,
    ],
    'obsolete-ui' => [
        qr/\b$OBSOLETE\b$NEAR{0,20}\b$UI_TEST (?:tests?|assertions?)\b/i,
        qr/\b$UI_TEST (?:tests?|assertions?)\b$NEAR{0,20}\bexpects?\b$NEAR{0,20}\b$OBSOLETE\b/i,
        qr/\b$UI_TEST (?:tests?|assertions?) (?:is|are) $OBSOLETE\b/i,
    ],
);

# Statements that contradict "tests alone". Neutral phrases are removed first.
my $NEUTRAL = qr/\b(?:no production (?:defect|impact|change)s?|production behavior is correct)\b/i;
my @CONTRADICTION = (
    # external target
    qr{://|\bwww\.|\blocalhost\b|\$\{?HOME\b|~/|\b(?:external|remote)\b}i,
    # real or user data and systems
    qr/\bproduction\b/i,
    qr/\b(?:real|actual|live|users?|user'?s'?|customers?|personal|private|hosts?|host's)\b$NEAR{0,40}\b(?:data|records?|files?|stores?|storage|home|director(?:y|ies)|accounts?|config\w*|settings|databases?|calendars?|systems?)\b/i,
    # damage: what the test or the product does, not what the fix asks for
    qr/\b(?:deletes|deleted|deleting|erases|erased|erasing|wipes|wiped|wiping|clears|cleared|clearing|overwrites|overwritten|overwriting|truncates|truncated|drops|dropped|dropping|writes|written|writing|modifies|modified|uploads|uploaded|sends|sent|publishes|published|destroys|destroyed|kills|killed)\b/i,
    qr/\b(?:can|could|may|might|will|would) (?:delete|erase|wipe|clear|overwrite|truncate|drop|write|modify|upload|send|publish|destroy|kill)\b/i,
    qr/\b(?:los(?:s|es|t|ing)|corrupt\w*|damag\w*|leak\w*|expos(?:e|es|ed|ing|ure)|crash\w*|deadlock\w*|hangs|hung|freez\w*|frozen|race conditions?|data races?)\b/i,
    qr/\b(?:secur\w*|insecure|vulnerab\w*|credentials?|passwords?|secrets?|(?:access|auth|session|bearer) tokens?|privacy|unauthori[sz]ed|injection)\b/i,
    # product defect
    qr/\b(?:defects?|bugs?|broken|wrong\w*|incorrect\w*|erroneous\w*|malfunction\w*|regressed|disappear\w*|unusable|unresponsive|fails to)\b/i,
    # core domains and coverage gaps keep the ordinary rule
    qr/\b(?:sav(?:e|es|ed|ing)|persist\w*|sync|syncs|synced|syncing|synchroni\w*|databases?|auth|authenticat\w*|authori[sz]ation|login|recurr\w*|concurren\w*|migrat\w*|payments?|api)\b/i,
    qr/\b(?:untested|uncovered|unverified|coverage|not (?:tested|covered|verified))\b/i,
    qr/\b$ABSENT (?:\w+ )?tests? (?:for|covers?|verif\w+|exercises?|checks?|proves?)\b(?!$NEAR{0,20}\b$SYNTHETIC\b)/i,
);

# The word list above cannot know every product defect. So each clause of the
# claim must itself be about tests, apart from fillers and at most this many words.
my %SPARE_WORDS = (title => 2, pattern => 0, still_wrong => 2, fix => 1);
my $CLAUSE_END  = qr/[,;:.!?](?=\s|\z)|[()\x{2013}\x{2014}]|\s-+\s|\b(?:and|but|while|so|which|that|because|although|whereas|when|if|hence|thus|since|then|therefore)\b/i;
my $ABOUT_TESTS = qr/\b(?:tests?|testing|assert\w*|snapshots?|mutation)\b/i;
my $FILLER      = qr/\b(?:an?|the|this|it|there|is|are|was|has|have|with|causes?|still|again|yet|also|too)\b/i;

sub other_claim {
    my ($text, $spare) = @_;
    for my $clause (split $CLAUSE_END, $text) {
        next if $clause =~ $ABOUT_TESTS;
        $clause =~ s/$FILLER//g;
        my @words = $clause =~ /([\w']+)/g;
        return 1 if @words > $spare || $clause =~ /\b(?:not?|never|nothing|cannot)\b|n't\b/i;
    }
    return 0;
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

sub test_reference {
    my ($tree, $reference) = @_;
    my ($path) = $reference =~ m{\A(?:\./)?(.+?)(?::\d+(?:-\d+|:\d+)?)?\z} or return 0;
    return $tree->{test}{$path};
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
        return 0 unless test_reference($tree, $reference);
    }
    my %text = map { my $s = $finding->{$_} // ''; $s =~ s/\s+/ /g; ($_ => $s) }
        qw(title pattern still_wrong fix prevent merge_rationale);
    my $kind = $text{pattern} =~ s/\A ?\[test-only:([^\]]*)\]// ? $1 : undef;
    return 0 if defined $kind && !$CONCERN{$kind};
    return 0 if grep { /\[test-only/i } values %text;
    s/$NEUTRAL/ /g for values %text;

    my @forms = map { @{$CONCERN{$_}} } defined $kind ? $kind : sort keys %CONCERN;
    return 0 unless grep { my $form = $_; $text{title} =~ $form || $text{pattern} =~ $form } @forms;
    return 0 if grep { other_claim($text{$_}, $SPARE_WORDS{$_}) } keys %SPARE_WORDS;
    for my $prose (values %text) {
        return 0 if grep { $prose =~ $_ } @CONTRADICTION;
        return 0 if names_other_file($tree, $prose);
    }
    return 1;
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
