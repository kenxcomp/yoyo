package TriVerification;
use strict;
use warnings;
use StrictJson qw(encode_compact_chars);

# Parse typed nodes at both trust boundaries (review submission and Phase 5).
sub validate_spec {
  my ($node) = @_;
  return 'expected an object' unless $node && $node->[0] eq 'obj';
  my $fields = $node->[1];
  for my $name (qw(invariant entrypoint scenario expected)) {
    my $value = $fields->{$name};
    return "$name must be a nonblank string"
      unless $value && $value->[0] eq 'str' && $value->[1] =~ /\S/;
  }
  return keys(%$fields) == 4 ? '' : 'unexpected verification field';
}

# An implementation proposal cannot replace a design decision. If reviewers
# differ, preserve every distinct runtime check even when design work wins.
sub council_error {
  my ($merged, $sources) = @_;
  my %priority = (advisory => 1, implementation => 2, design => 3);
  my $stage = $merged->{resolution_stage};
  my $kind = $merged->{reopen_kind};
  my @reopens = grep { length $_->{reopens} } @$sources;
  for my $source (@$sources) {
    return 'resolution_stage drops a higher priority finding'
      if $priority{$stage} < $priority{$source->{resolution_stage}};
  }
  if ($stage eq 'implementation') {
    my $selected = encode_compact_chars($merged->{verification});
    return 'verification must match a contributing implementation finding'
      unless grep { $_->{verification} && encode_compact_chars($_->{verification}) eq $selected } @$sources;
  }
  if (length $kind) {
    return 'reopen_kind must match a contributing reopen'
      unless grep { $_->{reopen_kind} eq $kind } @reopens;
    return 'reopen_kind must preserve revision_induced'
      if $kind ne 'revision_induced' && grep { $_->{reopen_kind} eq 'revision_induced' } @reopens;
  }
  return '';
}

sub record {
  my ($class, $finding, $sources) = @_;
  $class->{resolution_stage} = $finding->{resolution_stage};
  $class->{reopen_kind} = $finding->{reopen_kind};
  $class->{still_wrong} = $finding->{still_wrong};
  if ($finding->{resolution_stage} eq 'implementation') {
    $class->{status} = 'disposed';
    $class->{disposition} = 'moved-to-implement';
    $class->{disposition_note} = $finding->{prevent};
  }
  # A later reopen (including an advisory) cannot erase an earlier obligation.
  my %seen = map { encode_compact_chars($_) => 1 } @{$class->{verification_checks} || []};
  for my $source (@$sources) {
    my $check = $source->{verification} or next;
    push @{$class->{verification_checks}}, $check unless $seen{encode_compact_chars($check)}++;
  }
}

sub checklist {
  my ($class) = @_;
  return map { "- [ ] $class->{id} [$class->{severity}] " . encode_compact_chars($_) }
    @{$class->{verification_checks} || []};
}

sub ledger_section {
  my ($classes) = @_;
  my @checks = map { checklist($classes->{$_}) } sort keys %$classes;
  return join("\n", '## Implementation checks', '', @checks) . "\n";
}

sub check_plan {
  my ($classes, $typed_classes, $text, $ledger) = @_;
  my @errors;
  my %rows = map { $_ => 1 } split /\r?\n/, $text;
  for my $id (sort keys %$classes) {
    my $c = $classes->{$id};
    my $checks = $typed_classes->{$id}[1]{verification_checks};
    my $moved = ($c->{disposition} // '') eq 'moved-to-implement';
    next unless $checks || $moved || (($c->{resolution_stage} // '') eq 'implementation'
      && ($c->{disposition} // '') ne 'out-of-scope');
    if ($c->{id} ne $id || !$checks || $checks->[0] ne 'arr' || !@{$checks->[1]}) {
      push @errors, "$id missing verification checks";
      next;
    }
    for my $spec (@{$checks->[1]}) {
      my $error = validate_spec($spec);
      push @errors, "$id invalid verification: $error" if length $error;
    }
    for my $line (checklist($c)) {
      push @errors, "$id missing exact verification row in implement.md" unless $rows{$line};
    }
  }
  # The closure already pins the ledger digest. Reconcile its exact final
  # section with state so deleting a subset from state cannot shrink the gate.
  if (!@errors && defined $ledger) {
    my $section = ledger_section($classes);
    return 'verification checks differ from the reviewed ledger'
      unless length($ledger) >= length($section) && substr($ledger, -length($section)) eq $section;
  }
  return @errors;
}

1;
