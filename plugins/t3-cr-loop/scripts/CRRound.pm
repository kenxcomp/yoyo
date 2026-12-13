package CRRound;

# Read-only access to the existing t3-cr-state branch, lock and round formats.
use strict;
use warnings;
use Cwd qw(abs_path);
use Fcntl qw(:flock O_RDONLY O_NOFOLLOW O_NONBLOCK);
use JSON::PP;
use FindBin qw($RealBin);
use Exporter 'import';
our @EXPORT_OK = qw(snapshot round_data round_directory regular kv run_checked verify_snapshot);

sub run_checked {
    open my $pipe, '-|', @_ or die "cannot start $_[0]\n";
    local $/;
    my $out = <$pipe> // '';
    close $pipe or die "$_[0] failed\n";
    $out =~ s/\n\z//;
    return $out;
}

sub open_regular {
    my ($path) = @_;
    sysopen(my $fh, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        or die "missing or unsafe evidence file\n";
    die "expected a regular file with one link\n" unless -f $fh && (stat $fh)[3] == 1;
    return $fh;
}

sub regular {
    my ($path) = @_;
    my $fh = open_regular($path);
    local $/;
    my $bytes = <$fh> // '';
    die "incomplete read\n" if length($bytes) != -s $fh;
    close $fh or die "cannot close evidence file\n";
    return $bytes;
}

sub kv {
    my ($bytes) = @_;
    my %map;
    for my $line (split /\n/, $bytes) {
        next if $line =~ /^RULE\| /;
        die "invalid or duplicate state field\n"
            unless $line =~ /^([A-Za-z0-9_]+)=(.*)$/ && !exists $map{$1};
        $map{$1} = $2;
    }
    return \%map;
}

sub git_scope {
    my $root = run_checked(qw(git rev-parse --show-toplevel));
    my $branch = run_checked(qw(git branch --show-current));
    my $head = run_checked(qw(git rev-parse HEAD));
    die "missing checkout\n" unless length($branch) && length($root);
    return ($root, $branch, $head);
}

sub snapshot {
    my ($root, $branch, $head) = git_scope();
    my $paths = kv(run_checked('bash', "$RealBin/t3-cr-state.sh", 'paths'));
    my $dir = $paths->{STATE_DIR};
    my $common = abs_path(run_checked(qw(git rev-parse --git-common-dir)));
    die "invalid state directory\n" unless defined $common && defined $dir &&
        $dir =~ m{^\Q$common\E/t3-cr-loop/[A-Za-z0-9._-]+$} && (abs_path($dir) // '') eq $dir;
    my $lock = open_regular("$dir.lock");
    # A reviewer can wake up while the host still records this or another slot.
    my $tries = 20;
    until (flock($lock, LOCK_SH | LOCK_NB)) {
        die "state busy, retry after the writer finishes\n" unless $tries--;
        select(undef, undef, undef, 0.1);
    }
    die "pending transaction, use state recovery first\n" if -e "$dir/pending.tx" || -l "$dir/pending.tx";
    my $raw = regular("$dir/state");
    my $state = kv($raw);
    die "branch mismatch\n" unless ($state->{branch} // '') eq $branch;
    die "inconsistent review counters\n" unless
        ($state->{rounds_started} // '') =~ /\A[1-9][0-9]*\z/ &&
        ($state->{latest_finished_round} // '') =~ /\A(?:0|[1-9][0-9]*)\z/ &&
        $state->{latest_finished_round} <= $state->{rounds_started};
    return { dir => $dir, state => $state, raw => $raw, lock => $lock,
             root => $root, branch => $branch, head => $head };
}

sub verify_snapshot {
    my ($snap) = @_;
    my ($root, $branch, $head) = git_scope();
    die "checkout or state changed, discard and re-read\n"
        unless $root eq $snap->{root} && $branch eq $snap->{branch} && $head eq $snap->{head}
            && regular("$snap->{dir}/state") eq $snap->{raw};
}

sub round_directory {
    my ($snap, $dir) = @_;
    die "unexpected round directory\n" unless defined $dir &&
        $dir =~ m{^\Q$snap->{dir}\E/rounds/\d{3,}-[a-z-]+\z} && (abs_path($dir) // '') eq $dir;
    return $dir;
}

sub round_data {
    my ($snap, $dir, $owner) = @_;
    round_directory($snap, $dir);
    my $meta = regular("$dir/meta");
    my $m = kv($meta);
    my $raw = regular("$dir/active_round.json");
    my $json = JSON::PP->new->utf8->pretty->canonical;
    my $ar = $json->decode($raw);
    # Every active_round writer uses this canonical format. Re-encoding also
    # rejects duplicate keys before they can change owner/slot selection.
    die "unexpected active round encoding\n" unless $json->encode($ar) eq $raw;
    my %modes = ('initial-full'=>'full', full=>'full', incremental=>'incremental',
                 'step-back'=>'step-back', 'confirmation-full'=>'full', 'post-rebase-confirmation'=>'full');
    die "wrong worktree, owner or round purpose\n"
        unless $m->{root} eq $snap->{root} && length($m->{owner_thread_id}) &&
            (!defined $owner || $m->{owner_thread_id} eq $owner) &&
            ($modes{$m->{purpose}} // '') eq $m->{mode} &&
            $m->{round} =~ /^[1-9][0-9]*$/ &&
            $dir eq sprintf('%s/rounds/%03d-%s', $snap->{dir}, $m->{round}, $m->{purpose});
    for my $sha ($m->{reviewed_head}, $m->{base_sha}) {
        die "invalid Git SHA\n" unless $sha =~ /\A(?:[a-f0-9]{40}|[a-f0-9]{64})\z/;
    }
    my %match = (round=>'round', mode=>'mode', purpose=>'purpose', owner_thread_id=>'ownerThreadId',
                 base_ref=>'baseRef', base_sha=>'baseSha', reviewed_head=>'reviewedHead');
    for my $key (keys %match) {
        die "inconsistent round metadata\n" unless defined $ar->{$match{$key}} &&
            $ar->{$match{$key}} eq $m->{$key};
    }
    my $state = $snap->{state};
    my $active = ($ar->{status} // '') eq 'active';
    my $finished = ($ar->{status} // '') eq 'finished';
    die "inconsistent round status\n" if
        $m->{round} > $state->{rounds_started} ||
        $active != (($state->{active_round_dir} // '') eq $dir) ||
        ($active && $m->{round} != $state->{rounds_started}) ||
        $finished != ((-e "$dir/finished" || -l "$dir/finished") ? 1 : 0) ||
        ($finished && $m->{round} > $state->{latest_finished_round});
    if ($m->{round} == $state->{latest_finished_round}) {
        die "inconsistent latest review\n" unless $finished &&
            $m->{reviewed_head} eq $state->{last_reviewed_head} &&
            $m->{base_sha} eq $state->{last_reviewed_base_sha} &&
            $m->{mode} eq $state->{last_reviewed_mode} &&
            $m->{purpose} eq $state->{last_reviewed_purpose} &&
            $ar->{verdict} eq $state->{last_reviewed_verdict};
    }
    my ($key, $name) = $dir =~ m{/([^/]+)/rounds/([^/]+)$};
    my %seen;
    for my $slot (@{$ar->{slotOrder}}) {
        my $s = $ar->{slots}{$slot};
        die "invalid slot\n" if $slot !~ /\A[A-Za-z0-9._-]+\z/ || $slot =~ /^\.\.?$/ ||
            $seen{$slot}++ || ($s->{slot} // '') ne $slot;
        my $attempt = $s->{attempt} // '';
        if ($attempt eq '0') {
            die "invalid unclaimed slot\n" unless
                ($active && $s->{state} eq 'unclaimed') ||
                ($ar->{status} eq 'cancelled' && $s->{state} eq 'cancelled');
            next;
        }
        die "invalid slot claim\n" unless $attempt =~ /\A[12]\z/ &&
            $s->{clientRequestId} eq "t3-cr:$key:$name:$slot:a$attempt" &&
            $s->{state} =~ /\A(?:dispatching|running|waiting|cancel_requested|completed_valid|completed_invalid|failed|cancelled|interrupted)\z/;
        for my $field (qw(providerInstanceId model optionsJson dispatchedAt)) {
            die "missing slot routing\n" unless !ref($s->{$field}) && length($s->{$field} // '');
        }
        die "invalid slot options\n" unless ref(JSON::PP->new->utf8->decode($s->{optionsJson})) eq 'HASH';
    }
    die "incomplete slot list\n" unless keys(%seen) && keys(%seen) == keys(%{$ar->{slots}});
    return ($m, $ar, $meta, $raw);
}

1;
