#!/usr/bin/env perl
use strict;
use warnings;
use FindBin qw($Bin);
use lib "$Bin/lib";
use Test::More;
use TriReviewBudget ();

# Sanitized replay: only mode, frozen byte count, current BLOCKER count,
# blocking IDs and new IDs. D2 in R4 was OPTIONAL and does not block.
my @trace = (
  ['full',        11109, 6, [1..13],                 [1..13]],
  ['incremental', 36826, 6, [1..5,7..10,14,15],      [14,15]],
  ['incremental', 44742, 6, [1,3,4,7,8,9,14,15],     []],
  ['step-back',   49027, 6, [1,3,4,7,8,9,14,15,16],  [16]],
  ['incremental', 62910, 7, [1,2,3,4,7,8,9,14],      []],
  ['incremental', 66050, 7, [1,3,4,7,8,9,14],        []],
  ['incremental', 70655, 7, [1,3,4,7,8,9,14],        []],
);
my $review = { automatic_round_limit => TriReviewBudget::DEFAULT_LIMIT, rounds => [] };
my @signals;
for my $row (@trace) {
  my ($mode, $bytes, $high, $ids, $new) = @$row;
  push @{$review->{rounds}}, {
    mode => $mode, design_bytes => $bytes, blocker_count => $high,
    blocking_ids => [map { "D$_" } @$ids], new => [map { "D$_" } @$new],
  };
  push @signals, TriReviewBudget::assess($review);
}
is_deeply([map { @{$_->{stops}} } @signals[0..3]], [], 'through R4: structural review remains available');
is_deeply($signals[2]{warnings}, ['design-growth'], 'R3 flags growth despite fewer SHOULD_FIX findings');
is_deeply($signals[3]{new}, ['D16'], 'R4 discovered a new blocking class');
is_deeply($signals[4]{stops}, ['round-budget','post-step-back-stall'], 'R5 stops before automatic R6');
for my $i (5,6) {
  is_deeply($signals[$i]{stops}, ['round-budget'], 'budget stays exhausted after extra rounds');
  is_deeply($signals[$i]{warnings}, ['design-growth','repeated-blocking'], 'repeated issues visible');
}
my $rounds = $review->{rounds};
ok(!defined TriReviewBudget::assess({rounds => $rounds}), 'existing histories retain original routing');
my $short = { %$review, rounds => [@$rounds[3,4]] };
is_deeply(TriReviewBudget::assess($short)->{stops}, ['post-step-back-stall'], 'stall independently stops early');
for my $change (
  { blocking_ids => ['D1'], blocker_count => 1 },
  { blocking_ids => [], blocker_count => 0 },
  { new => ['D2'] },
  { blocker_count => 5 },
) {
  my $progress = { %$short, rounds => [$rounds->[3], {%{$rounds->[4]}, %$change}] };
  is_deeply(TriReviewBudget::assess($progress)->{stops}, [], 'progress, clean or new evidence avoids early stop');
}
my $induced = { %$short, rounds => [
  map { +{ %$_, revision_induced => ['D3'] } } @{$short->{rounds}}
]};
is_deeply(TriReviewBudget::assess($induced)->{warnings}, ['revision-induced'],
  'successive repairs introducing new failures trigger a warning');
done_testing();
