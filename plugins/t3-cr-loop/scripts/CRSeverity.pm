package CRSeverity;

# Decides which P2 findings of a ui-light round concern tests alone. `finish`
# calls it after the evidence is bound. It only returns indices.
#
# A wrong "yes" hides a real defect, a wrong "no" costs one ordinary P2. So this
# accepts only complete statements that it knows: every clause must have a test as
# its subject, and every remedy a test as its object. Any other wording keeps P2 on
# purpose. The prompt is the main path to P3. Do not add words to chase a miss.
use strict;
use warnings;
use Encode ();

# Same sentence. The dots inside file names do not end one.
my $NEAR = qr/(?:[^.;!?\n]|\.(?=\w))/;

my $WEAK      = qr/(?:weak|loose|lax|vague|imprecise|permissive|lenient|brittle|strict|broad)/;
my $SYNTHETIC = qr/(?:synthetic|contrived|artificial|hypothetical)/i;
my $ABSENT    = qr/(?:no|missing|lacks?|absent|without)/i;
my $UNCLEAR   = qr/(?:unclear|vague|misleading|inconsistent|confusing)/;
my $OBSOLETE  = qr/(?:obsolete|outdated|stale|leftover|former|old|previous)/;
my $ENV       = qr/(?:environment|locale|time ?zone|terminal|shell|screen size|fonts?)/;

# Phrases. $NAME is one free word before a noun, so a verb has no room there.
my $DET    = qr/(?:an?|the|this|these|its|each|some|all)/;
my $ADJ    = qr/(?:$WEAK|$SYNTHETIC|$OBSOLETE|new|existing|current|same|exact|remaining)/;
my $NAME   = qr/(?!(?:not?|never|nothing|few|only|cannot|$ABSENT|$DET|in|on|with|under|by|from|for|of|at|to)\b)[\w'-]+/;
my $UI     = qr/(?:snapshot|layout|pixel|screenshot)/;
my $KIND   = qr/(?:$UI|unit|ui|visual|regression|mutation|edge|test)/;
my $NOUN   = qr/(?:tests?(?: (?:case|file|function|method|suite)s?)?|assertions?|testfile)/;
my $IMAGE  = qr/(?:snapshots?|screenshots?)/;
my $PROOF  = qr/mutation (?:proof|testing|tests?|cycles?|evidence)/;
my $NAMING = qr/tests? (?:(?:case|file|function|method) )?(?:names?|naming|style|formatting)/;
my $LEAD   = qr/(?:$DET )?(?:$ADJ )*/;
my $TEST   = qr/$LEAD(?:(?:$NAME )?(?:$KIND )*$NOUN|(?:$KIND )*$IMAGE)(?: in testfile)?/;
my $UITEST = qr/$LEAD(?:(?:$NAME )?$UI (?:$KIND )?$NOUN|(?:$KIND )*$IMAGE)(?: in testfile)?/;

# What a test expects or concerns is free text. What it reveals, hides or allows is
# a claim of its own, and so is the coverage it lacks.
my $CLAIM  = qr/(?:show(?:s|ed|ing)?|reveal(?:s|ed|ing)?|demonstrat(?:es?|ed|ing)|report(?:s|ed|ing)?|captur(?:es?|ed|ing)|notic(?:es?|ed|ing)|detect(?:s|ed|ing)?|catch(?:es|ing)?|caught|hid(?:es?|ing)?|mask(?:s|ed|ing)?|miss(?:es|ed)?|conceal(?:s|ed|ing)?|allow(?:s|ed|ing)?|permit(?:s|ted|ting)?|let(?:s|ting)?|caus(?:es?|ed|ing)|has|have|contains?|coverage)/;
my $WORD   = qr/[\w#%'\x{2019}\/-]+/;
my $OBJECT = qr/(?!.*\b$CLAIM\b)$WORD(?: $WORD){0,11}/;
my $ABOUT  = qr/(?: (?:for|in|on|of|from) $OBJECT)?/;
my $IS     = qr/(?:is|are|remains?)(?: (?:still|now|also|again))?/;
my $NO     = qr/(?:(?:there $IS|$TEST(?: (?:has|have|$IS))?) )?(?:still )?$ABSENT/;

# Statements by the kind of concern they state.
my %STATEMENT = (
    'assertion' => [
        qr/$LEAD(?:(?:too|overly) )?$WEAK (?:$NAME )?(?:$KIND )*$NOUN$ABOUT/,
        qr/$TEST $IS (?:(?:(?:too|overly) )?$WEAK|not (?:strict|specific|precise|exact))(?: enough)?$ABOUT/,
        qr/$TEST (?:still )?accepts? any $OBJECT/,
        qr/$TEST (?:has|have|uses?|contains?) $LEAD$WEAK (?:$NAME )?assertions?$ABOUT/,
    ],
    'style' => [
        qr/$LEAD$UNCLEAR (?:$NAME )?$NAMING$ABOUT/,
        qr/$LEAD(?:$NAME )?$NAMING $IS $UNCLEAR$ABOUT/,
        qr/$LEAD(?:$NAME )?$NAMING (?:(?:does|do) not follow|violates?|differs? from) $OBJECT/,
    ],
    'synthetic-edge' => [
        qr/$NO $LEAD$SYNTHETIC (?:$NAME )?(?:(?:edge )?cases?|(?:$KIND )*$NOUN)$ABOUT/,
        qr/$NO tests? (?:for|of|with) (?:$DET )?$SYNTHETIC $OBJECT/,
        qr/$LEAD$SYNTHETIC (?:$KIND )*(?:cases?|$NOUN) $IS (?:missing|absent)$ABOUT/,
    ],
    'environment' => [ qr/$TEST (?:assumes?|depends? on|relies on|rely on) (?=.*\b$ENV\b)$OBJECT/ ],
    'mutation' => [
        qr/$NO (?:$DET )?(?:$NAME )?$PROOF(?: (?:is|was|were) (?:recorded|provided))?$ABOUT/,
        qr/(?:$DET )?$PROOF $IS (?:missing|absent)$ABOUT/,
    ],
    'obsolete-ui' => [
        qr/(?=(?:$DET )?$OBSOLETE )$UITEST$ABOUT/,
        qr/$UITEST $IS $OBSOLETE$ABOUT/,
        qr/$UITEST (?:still )?(?:expects?|describes?) (?=.*\b(?:$OBSOLETE|removed|redesigned|retired)\b)$OBJECT/,
    ],
);
# Statements about tests that state no concern by themselves.
my @DETAIL = (
    qr/$TEST (?:still )?(?:expects?|assumes?|accepts?|compares?|checks?|describes?|matches) $OBJECT/,
    qr/(?:in|for) $TEST/,
);

# Remedies: a request whose direct object is a test, a test name or visual evidence.
my $GOAL    = qr/(?!.*\b(?:by|via|through|using|after|before)\b)$OBJECT/;
my $CHECK   = qr/(?:compare|assert|expect)/;
my $VISUAL  = qr/(?:(?:visual|$IMAGE|mutation) (?:verification|checks?|review|evidence|inspection|comparisons?|proof)|exact comparisons?|evidence)/;
my $WORK_ON = qr/$LEAD(?:(?:$NAME )?(?:(?:$KIND )*(?:$NOUN|$IMAGE)|$VISUAL|$NAMING|$PROOF)|naming conventions?)/;
my $REQUEST = qr/(?:do\ not\ )?(?:
      (?:$NAME\ (?:on\ )?)?$WORK_ON (?:
          \ (?:for|in|on|of|from)\ (?!.*\b(?:to|with)\b)$GOAL | \ with\ $WORK_ON | \ to\ $CHECK\ $GOAL )?
    | add\ $LEAD$SYNTHETIC\ (?:edge\ )?cases?(?:\ (?:for|of)\ $GOAL)?
    | (?:delete|remove|retire)\ $WORK_ON\ with\ $GOAL
    | (?:keep|retain|preserve|maintain|reuse|use|rely\ on)\ $LEAD(?:$IMAGE|visual|tests?)\ coverage (?:\ (?:for|of)\ $GOAL)?
    | $CHECK\ $GOAL )/x;

# Statements that contradict "tests alone". Neutral phrases are removed first.
my $NEUTRAL = qr/\b(?:there (?:is|are) )?(?:no production (?:defect|impact|change)s?|production behavior is correct)\b/i;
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
    qr/\b(?:untested|uncovered|unverified|not (?:tested|covered|verified))\b/i,
    qr/\b$ABSENT (?!(?:$SYNTHETIC|mutation)\b)(?:\w+ )?tests? (?:for|covers?|verif\w+|exercises?|checks?|proves?)\b(?!$NEAR{0,20}\b$SYNTHETIC\b)/i,
);

my $CLAUSE_END = qr/[;!?()\x{2013}\x{2014}]|(?<!\d)[.,:]|[.,:](?!\d)|\s-+\s|\b(?:and|but|yet|once|while|as|so|which|that|because|although|though|unless|until|where|whereas|when|if|hence|thus|since|then|therefore)\b/i;

# A path that names_other_file judges stands for its test. Quotes carry no meaning.
sub clauses {
    my ($text) = @_;
    $text =~ s/["`\x{201c}\x{201d}]//g;
    $text =~ s{(?<!\S)(?:\./)?([^\s,;()\x{2013}\x{2014}]+\.[a-z]\w*)(?::\d+(?:[-:]\d+)?)?}{test_file($1) ? 'testfile' : $&}ge;
    return grep { length } map { join ' ', split } split $CLAUSE_END, $text;
}

sub matches {
    my ($clause, @forms) = @_;
    return scalar grep { lc($clause) =~ /\A(?:$_)\z/ } @forms;
}

# The kinds of concern that the text states, or nothing if a clause is no known statement.
sub stated_concerns {
    my ($text) = @_;
    my %kinds = ('' => 1);
    for my $clause (clauses($text)) {
        my @found = grep { matches($clause, @{$STATEMENT{$_}}) } keys %STATEMENT;
        return unless @found || matches($clause, @DETAIL);
        @kinds{@found} = ();
    }
    return keys %kinds;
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
    my %text = map { my $s = $finding->{$_} // ''; $s =~ s/\A\s+|\s+\z//g; $s =~ s/\s*\R\s*/; /g; $s =~ s/\s+/ /g; ($_ => $s) }
        qw(title pattern still_wrong fix prevent merge_rationale);
    my $kind = $text{pattern} =~ s/\A ?\[test-only:([^\]]*)\]// ? $1 : undef;
    return 0 if defined $kind && !$STATEMENT{$kind};
    return 0 if grep { /\[test-only/i } values %text;
    s/$NEUTRAL/;/g for values %text;

    my %stated;
    for my $field (qw(title pattern still_wrong)) {
        my @kinds = stated_concerns($text{$field}) or return 0;
        @stated{@kinds} = () if $field ne 'still_wrong';
    }
    delete $stated{''};
    return 0 unless defined $kind ? exists $stated{$kind} : %stated;
    return 0 if grep { !matches($_, $REQUEST) } map { clauses($_) } @text{qw(fix prevent)};
    return 0 if $text{merge_rationale} =~ /\bcoverage\b/i;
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
