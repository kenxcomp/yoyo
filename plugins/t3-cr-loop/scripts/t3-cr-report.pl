#!/usr/bin/env perl
# Deterministic, read-only CR evidence index. Never a substitute for finish,
# risk/rules decisions, or the Step 8 tests and final gate.
use strict;
use warnings;
use FindBin qw($RealBin);
use lib $RealBin;
use CRRound qw(snapshot round_data regular kv run_checked verify_snapshot);
use Digest::SHA qw(sha256_hex);
use JSON::PP;

# The only accepted difference between the merged result and the ledger fragment
# is the one that finish sealed in active_round.json and showed in the verdict.
sub reclassified {
    my ($dir, $ar, $v) = @_;
    my $json = JSON::PP->new->canonical;
    my $merged = JSON::PP->new->utf8->decode(regular("$dir/merged-result.json"))->{findings};
    my @headers = map { /^### (C\d+)(?: \(reopened\))? \[(P[0-3])\] / ? [$1, $2] : () }
        split /\n/, regular("$dir/ledger-fragment.md");
    die "missing ledger provenance\n" unless @headers == @$merged;
    my @entries;
    for my $index (0 .. $#headers) {
        my ($class, $level) = @{$headers[$index]};
        my $original = $merged->[$index]{severity};
        next if $level eq $original;
        die "unexplained severity change\n" unless $original eq 'P2' && $level eq 'P3';
        push @entries, {index => $index, class => $class, original => 'P2', effective => 'P3',
                        rule => 'ui-test-only-v1'};
    }
    my $expected = @entries ? $json->encode(\@entries) : '';
    my $sealed = exists $ar->{reclassified} ? $json->encode([$ar->{reclassified}]) : '[]';
    die "inconsistent reclassification\n" unless $sealed eq "[$expected]" &&
        (exists $v->{RECLASSIFIED} ? $v->{RECLASSIFIED} : '') eq $expected;
    return \@entries;
}

sub finished_evidence {
    my ($dir, $m, $ar, $raw, $hashes) = @_;
    my $verdict = regular("$dir/verdict");
    die "incomplete finished transaction\n" unless -d "$dir/tx" && !-l "$dir/tx" &&
        regular("$dir/finished") eq '' && regular("$dir/tx/verdict.out") eq $verdict &&
        regular("$dir/tx/active_round.json") eq $raw;
    my $v = kv($verdict);
    die "inconsistent verdict\n" unless $v->{VERDICT} eq $ar->{verdict} &&
        $v->{ROUND} eq $m->{round} && $v->{PURPOSE} eq $m->{purpose} &&
        $v->{MODE} eq $m->{mode} && $v->{REVIEWED_HEAD} eq $m->{reviewed_head} &&
        $v->{BASE_SHA} eq $m->{base_sha} && $v->{RESULT_JSON} eq "$dir/merged-result.json";
    $hashes->{verdict} = sha256_hex($verdict);
    for my $name (qw(merged-result.json review.md ledger-fragment.md dismissed-findings.json)) {
        next if $name eq 'dismissed-findings.json' && !-e "$dir/$name" && !-l "$dir/$name";
        $hashes->{$name} = sha256_hex(regular("$dir/$name"));
    }
    my $counts = kv(run_checked($^X, "$RealBin/parse-review.pl", '--validate-only',
                                "$dir/merged-result.json", '--allow-sources'));
    die "merged result drift\n" if $hashes->{'merged-result.json'} ne sha256_hex(regular("$dir/merged-result.json"));
    my $changed = reclassified($dir, $ar, $v);
    $counts->{P2} -= @$changed;
    $counts->{P3} += @$changed;
    for my $sev (qw(P0 P1 P2 P3)) {
        die "finding counts changed\n" unless $counts->{$sev} eq $v->{$sev};
    }
    my @fields = qw(VERDICT P0 P1 P2 P3 NEW_CLASSES REOPENED RECURRING
                    STEP_BACK_REOPEN_BREACHED RULES_NEED_HUMAN RISK_CLASSES
                    RISK_PROMPT_MANDATORY P1_APPEAL_ELIGIBLE STOP_REQUIRED STOP_REASON);
    return {(map { $_ => $v->{$_} } @fields), @$changed ? (RECLASSIFIED => $changed) : ()};
}

sub evidence {
    my ($snap, $dir, $owner) = @_;
    my ($m, $ar, $meta, $raw) = round_data($snap, $dir, $owner);
    my %hashes = (meta => sha256_hex($meta), 'active_round.json' => sha256_hex($raw));
    my @slots;
    my $valid = 0;
    for my $id (@{$ar->{slotOrder}}) {
        my $s = $ar->{slots}{$id};
        my $state = $s->{state};
        if ($state eq 'completed_valid') {
            my $name = "result-$id-a$s->{attempt}.json";
            die "wrong slot artifact\n" unless $s->{attempt} =~ /^[12]$/ && $s->{resultFile} eq "$dir/$name";
            $hashes{$name} = sha256_hex(regular("$dir/$name"));
            die "changed canonical slot evidence\n" unless $hashes{$name} eq $s->{resultSha256};
            $valid++;
        } elsif ($ar->{status} eq 'finished') {
            die "unapproved partial result\n" unless length($ar->{partialApproved} // '') &&
                $state =~ /\A(completed_invalid|failed|cancelled|interrupted)\z/;
        }
        push @slots, {map { $_ => $s->{$_} } qw(slot attempt state providerInstanceId model)};
    }
    my $status = $ar->{status};
    die "unknown review status\n" unless $status =~ /\A(active|cancelled|drifted|finished)\z/;
    my $name = (split m{/}, $dir)[-1];
    my $row = {round => $ar->{round}, mode => $m->{mode}, source => $name,
               base => $m->{base_sha}, head => $m->{reviewed_head}, slots => \@slots,
               status => $status, sha256 => \%hashes};
    # A moving or removed base can invalidate a review with an unchanged HEAD.
    my $historical = $row->{head} ne $snap->{head} || $row->{round} != $snap->{state}{rounds_started};
    unless ($historical) {
        my $current = eval { run_checked(qw(git rev-parse --verify --quiet --end-of-options), "$m->{base_ref}^{commit}") };
        $historical = !defined($current) || $current ne $row->{base};
    }
    $row->{historical} = $historical ? JSON::PP::true : JSON::PP::false;
    if ($status eq 'finished') {
        die "no valid reviewer\n" unless $valid;
        $row->{finish} = finished_evidence($dir, $m, $ar, $raw, \%hashes);
    }
    return $row;
}

sub escape_cell {
    my ($text) = @_;
    $text =~ s/[\x00-\x1f\x7f]/ /g;
    $text =~ s/([\\|`*_\[\]<>&!])/\\$1/g;
    return $text;
}

sub markdown {
    my ($rows, $digest) = @_;
    my $md = "## CR evidence\n\n| Round | Mode | Reviewed HEAD / base | Reviewers | Round outcome | P0/1/2/3 | New / reopened / recurring |\n" .
        "|---|---|---|---|---|---|---|\n";
    for my $row (@$rows) {
        my $v = $row->{finish};
        my $models = join(', ', map {
            "$_->{slot} $_->{providerInstanceId}/$_->{model} a$_->{attempt} $_->{state}"
        } @{$row->{slots}});
        my $outcome = $v ? $v->{VERDICT} : $row->{status};
        $outcome .= " ($v->{STOP_REASON})" if $v && $v->{STOP_REQUIRED};
        $outcome .= ' [historical]' if $row->{historical};
        my $counts = $v ? join('/', @$v{qw(P0 P1 P2 P3)}) : '-';
        my $classes = $v ? join(' / ', map { length($_) ? $_ : '-' } @$v{qw(NEW_CLASSES REOPENED RECURRING)}) : '-';
        my @cells = ($row->{source}, $row->{mode}, "$row->{head} / $row->{base}", $models, $outcome, $counts, $classes);
        $md .= '| ' . join(' | ', map {escape_cell($_)} @cells) . " |\n";
    }
    for my $row (@$rows) {
        my $changed = $row->{finish} && $row->{finish}{RECLASSIFIED} or next;
        $md .= "\nReclassified in $row->{source}: " .
            join(', ', map { "$_->{class} $_->{original} to $_->{effective}" } @$changed) . " (ui-test-only-v1)\n";
    }
    return $md . "\nRound artifacts under rounds/. Index SHA-256 $digest\n" .
        "Review outcomes only. Check ledger decisions, test results and final gate separately.\n";
}

my $index = @ARGV && $ARGV[0] eq '--index';
shift if $index;
die "usage: t3-cr-report.pl [--index] OWNER ROUND_DIR...\n" unless @ARGV >= 2;
my $owner = shift;
my $snap = snapshot();
my @rows = sort { $a->{round} <=> $b->{round} } map { evidence($snap, $_, $owner) } @ARGV;
my $last;
for my $row (@rows) {
    die "duplicate or missing intervening round\n" if defined $last && $last+1 != $row->{round};
    $last = $row->{round};
}
verify_snapshot($snap);
my $bytes = JSON::PP->new->canonical->utf8->encode({v=>1, rounds=>\@rows}) . "\n";
print $index ? $bytes : markdown(\@rows, sha256_hex($bytes));
