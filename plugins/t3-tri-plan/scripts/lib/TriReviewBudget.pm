package TriReviewBudget;
use strict;
use warnings;

# Only fresh review histories opt in. A missing limit belongs to a pre-budget
# plan and must never change its route when the plugin is upgraded.
use constant DEFAULT_LIMIT => 5;

sub assess {
  my ($review) = @_;
  my $limit = $review->{automatic_round_limit} or return;
  my $rounds = $review->{rounds};
  my $n = scalar @$rounds;
  my $last = $rounds->[-1] || {};
  my $prev = $n >= 2 ? $rounds->[-2] : {};
  my $initial = $n ? $rounds->[0]{design_bytes} : 0;
  my $bytes = $last->{design_bytes} // 0;
  my %prior = map { $_ => 1 } @{$prev->{blocking_ids} || []};
  my @blocking = @{$last->{blocking_ids} || []};
  my %new = map { $_ => 1 } @{$last->{new} || []};
  my @new = grep { $new{$_} } @blocking;
  my @reopened = grep { !$new{$_} } @blocking;
  my @repeated = grep { $prior{$_} } @blocking;
  my @warnings;
  my @stops;
  my %induced = map { $_ => 1 } @{$prev->{revision_induced} || []};
  push @warnings, 'revision-induced' if grep { $induced{$_} } @{$last->{revision_induced} || []};
  push @stops, 'round-budget' if $n >= $limit;

  # Compare committed snapshots, never the mutable class table. A smaller
  # backlog can still hide an increase in the most severe findings.
  my $high = $last->{blocker_count} // 0;
  my $prior_high = $prev->{blocker_count} // 0;
  my $stalled = $high > $prior_high ||
    ($high == $prior_high && @blocking >= keys(%prior));
  if (@repeated && ($stalled || ($high && $high == $prior_high)) && $initial && $bytes > 2 * $initial) {
    push @warnings, 'design-growth';
  }
  if (@repeated && !@new) {
    my %prior_new = map { $_ => 1 } @{$prev->{new} || []};
    push @warnings, 'repeated-blocking' unless grep { $prior_new{$_} } keys %prior;
    push @stops, 'post-step-back-stall' if $stalled && $prev->{mode} eq 'step-back';
  }
  return {
    rounds => $n, limit => $limit, blocking => \@blocking,
    new => \@new, reopened => \@reopened, repeated => \@repeated,
    initial_bytes => $initial, design_bytes => $bytes,
    warnings => \@warnings, stops => \@stops,
  };
}

sub report {
  my ($review) = @_;
  my $a = assess($review) or return '';
  my $report = "REVIEW_ROUNDS=$a->{rounds}\nAUTOMATIC_ROUND_LIMIT=$a->{limit}\n";
  return $report unless $a->{rounds};
  $report .= "INITIAL_DESIGN_BYTES=$a->{initial_bytes}\nDESIGN_BYTES=$a->{design_bytes}\n";
  for my $key (qw(blocking new reopened repeated warnings stops)) {
    $report .= 'REVIEW_' . uc($key) . '=' . join(',', @{$a->{$key}}) . "\n";
  }
  return $report;
}

1;
