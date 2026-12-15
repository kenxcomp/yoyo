package TriContribution;

use strict;
use warnings;
use Cwd qw(abs_path);
use Digest::SHA qw(sha256_hex);
use Encode qw(encode);
use File::Spec ();
use Fcntl qw(O_WRONLY O_CREAT O_EXCL);
use FindBin qw($Bin);
use POSIX ();
use StrictJson qw(decode_strict encode_compact load_json_file);
use TriTx qw(read_raw_file);

# Project only from already committed state. Never hand the sibling collector
# an artifact path, a child id, or access to the pre-reveal candidate mapping.
my $collector = "$Bin/../../t3-workflow/scripts/t3-contribution.py";
my (@events, %pending);
my $run = qr/run-p1-[0-9]+-[0-9]+-[0-9]+/;
my $transition = qr/start|result|failed|cancelled|superseded/;
my %effort = map { $_ => 1 } qw(none minimal low medium high xhigh max ultra persistent ultrathink auto);

sub _queue {
  my ($round, $kind, %fields) = @_;
  return unless defined($round) && $round =~ /\A$run\z/;
  return if grep { $_->{kind} eq $kind && $_->{round} eq $round } @events;
  push @events, {kind => $kind, round => $round, %fields};
}

# Record dispatch scope only when opted in at commit time. The collector also
# checks live consent. Avoid importing the optional workflow on standalone installs.
sub _enabled {
  return 0 unless -f $collector;
  return $ENV{T3_WORKFLOW_METRICS} eq '1' if exists $ENV{T3_WORKFLOW_METRICS};
  return 0 unless $ENV{HOME} && -f "$ENV{HOME}/.config/t3-workflow/strategy.json";
  local $?;
  my $pid = fork();
  return 0 unless defined $pid;
  if (!$pid) {
    open(STDOUT, '>', File::Spec->devnull) or POSIX::_exit(1);
    open(STDERR, '>&', STDOUT) or POSIX::_exit(1);
    alarm 2;
    exec('python3', '-I', '-B', '-c',
         'import sys; sys.path.insert(0, sys.argv[1]); from policy.preferences import metrics_enabled; sys.exit(not metrics_enabled())',
         "$Bin/../../t3-workflow") or POSIX::_exit(1);
  }
  return waitpid($pid, 0) == $pid && $? == 0;
}

my $scope;
sub scope {
  $scope //= _enabled() ? (length($ENV{T3_MODEL_WORKFLOW} // '') ? 'bound' : 'standalone') : '';
  return $scope;
}

# Journal only the scope, design run and transition in the existing transaction.
# Never persist a projection or a mapping for the observer to replay.
sub notices {
  my @items = grep { ($_->[0] // '') =~ /\A$run\z/ } @_;
  return undef unless @items && scope();
  return {scope => scope(), items => \@items};
}

# Empty, task-specific markers live outside the checkout. Keep only the
# original scope and anonymous transition until the collector acknowledges.
my $root;
sub _outbox {
  my ($dir) = @_;
  if (!defined $root) {
    my ($rc, $git) = TriTx::_git($dir, 'rev-parse', '--absolute-git-dir');
    return undef if $rc;
    chomp $git;
    return undef unless -d $git && -O $git && !-l $git;
    $root = "$git/tri-plan-notices-" . sha256_hex($dir);
  }
  return undef if -l $root || (-e $root && (!-d $root || !-O $root || (stat($root))[2] & 0077));
  return $root;
}

sub _safe_marker {
  my ($file) = @_;
  return !-l $file && -f _ && -z _ && -O _ && (stat(_))[3] == 1;
}

sub retry {
  my ($dir, $render) = @_;
  return unless -f $collector && ($ENV{T3_WORKFLOW_METRICS} // '1') eq '1';
  my $path = _outbox($dir) or return;
  return unless -d $path && scope();
  opendir(my $dh, $path) or return;
  my (@items, $active);
  while (my $name = readdir($dh)) {
    next unless $name =~ /\A$scope-($run)-($transition)\z/ && _safe_marker("$path/$name");
    my ($id, $action) = ($1, $2);
    if ($action eq 'result') {
      # Superseded designs may no longer have a live reveal. Do not let
      # their markers starve invalidations or match a newer candidate set.
      $active //= eval { load_json_file("$dir/planning-state.json")->{phases}{'1'}{design_run_id} } // '';
      next unless $active eq $id;
    }
    push @items, [$id, $action];
    last if @items == 16;
  }
  closedir($dh);
  committed($dir, {scope => $scope, items => \@items}, $render, 1);
}

sub committed {
  my ($dir, $notice, $render, $retry) = @_;
  return unless scope() && ($notice->{scope} // '') eq scope();
  my $path = _outbox($dir);
  mkdir($path, 0700) if $path && !$retry && !-e $path;
  for my $item (@{$notice->{items}}) {
    my ($id, $action) = @$item;
    next unless $id =~ /\A$run\z/ && $action =~ /\A$transition\z/;
    my $marker = $path && "$path/$scope-$id-$action";
    if ($marker) {
      next if $pending{$marker};
      if ($retry) {
        next unless _safe_marker($marker);
      } elsif (sysopen(my $fh, $marker, O_WRONLY | O_CREAT | O_EXCL, 0600)) {
        close($fh);
      }
    } elsif ($retry) {
      next;
    }
    my $before = scalar @events;
    if ($action eq 'start') {
      _queue($id, 'plan_start');
    } elsif ($action eq 'result') {
      my $st = load_json_file("$dir/planning-state.json");
      next unless ($st->{phases}{'1'}{design_run_id} // '') eq $id;
      result($st, $dir, $render);
    } else {
      void($id, $action);
    }
    $pending{$marker} = 1 if @events > $before && $marker && _safe_marker($marker);
  }
}

sub void { _queue($_[0], 'plan_void', reason => $_[1]); }

sub supersedable_id {
  my ($st) = @_;
  my $p1 = $st->{phases}{'1'};
  # A degraded or unidentified run already has a terminal void receipt.
  return undef unless ref($p1) eq 'HASH' && ref($p1->{candidates}) eq 'HASH'
      && keys(%{$p1->{candidates}}) == 3;
  my $p2 = $st->{phases}{'2'};
  return undef if ref($p2) eq 'HASH' && ($p2->{status} // '') eq 'completed'
      && !design_targets($st->{blind_map});
  return $p1->{design_run_id};
}

sub route {
  my ($target) = @_;
  return undef unless ref($target) eq 'HASH';
  my %route = (provider => $target->{providerInstanceId}, model => $target->{model},
               effort => $target->{effort} // '');
  $route{effort} = '' if ref($route{effort}) || !$effort{$route{effort}};
  return undef if grep { !defined || ref || length > 160 || /[\s\p{Cc}]/ } values %route;
  return undef unless length($route{provider}) && length($route{model});
  return \%route;
}

# Shared roster validation is pure and independent of collection consent.
sub design_targets {
  my ($map) = @_;
  return unless ref($map) eq 'HASH';
  my (%routes, %seen);
  for my $slot (qw(candidate-a candidate-b candidate-c)) {
    my $route = route($map->{$slot}) or return;
    return if $seen{$route->{provider}}{$route->{model}}++;
    $routes{$slot} = $route;
  }
  return \%routes;
}

sub result {
  my ($st, $dir, $render) = @_;
  my $id = $st->{phases}{'1'}{design_run_id};
  return unless $id && scope() && ($st->{phases}{'2'}{receipt_scope} // '') eq scope();
  eval {
    my $p2 = $st->{phases}{'2'};
    return unless $p2->{phase2a_locked} && $p2->{status} eq 'completed';
    my $map = $st->{blind_map};
    return unless ref($map) eq 'HASH' && keys(%$map) == 3;
    # Manual Phase 2b may only have checked the locked prefix. Require the
    # canonical attribution table before exporting the anonymous slot order.
    my $body = read_raw_file("$dir/synthesis-body-locked.md");
    my $reveal = encode('UTF-8', $render->($map, $p2->{primary_winner}));
    return unless sha256_hex($body . $reveal) eq $p2->{synthesis_sha256};
    my $raw = read_raw_file("$dir/blind-eval.json");
    return unless sha256_hex($raw) eq $p2->{blind_eval_sha256};
    my $eval = decode_strict($raw);
    return unless $eval->{primary_winner} eq $p2->{primary_winner};
    my $targets = design_targets($map) or return void($id, 'unknown');
    my %picks;
    $picks{$_->{source_slot}}++ for @{$eval->{cherry_picks}};
    my (@candidates, $winner);
    for my $slot (sort keys %$map) {
      return unless ($map->{$slot}{candidate_sha256} // '') eq $p2->{candidates}{$slot};
      my $target = $targets->{$slot};
      $winner = scalar(@candidates) if $slot eq $eval->{primary_winner};
      push @candidates, {%$target, picks => $picks{$slot} // 0};
    }
    return unless defined $winner;
    my $judge = $p2->{judge_route};
    my $clean = ref($judge) eq 'HASH' ? route({
      providerInstanceId => $judge->{provider}, model => $judge->{model}, effort => $judge->{effort},
    }) : undef;
    _queue($id, 'plan_result', candidates => \@candidates, winner => $winner, judge => $clean);
  };
}

sub _case_id {
  my ($task, $repo) = @_;
  return sha256_hex("plan\0" . File::Spec->abs2rel($task, $repo));
}

# Read-only membership check for previously observed reveals. Only echo
# matching pseudonyms. Never send planning state or a new run to Insights.
sub current_reveals {
  my ($repo) = @_;
  my %wanted;
  while (<STDIN>) {
    chomp;
    $wanted{$1}{$_} = 1 if /\A([a-f0-9]{64}) [a-f0-9]{64} (?:bound|standalone)\z/;
  }
  my $tasks = "$repo/.trellis/tasks";
  TriTx::ensure_no_symlink_components($repo, $tasks);
  opendir(my $dh, $tasks) or return;
  while (defined(my $name = readdir($dh))) {
    next if $name eq '.' || $name eq '..';
    my $task = "$tasks/$name";
    my $case = sha256_hex(_case_id($task, $repo));
    next unless $wanted{$case};
    my $dir = "$task/research/plans";
    my $file = "$dir/planning-state.json";
    eval {
      TriTx::ensure_no_symlink_components($repo, $file);
      return unless -f $file && !-e "$dir/.pending.tx.json";
      my $phases = load_json_file($file)->{phases};
      my $id = $phases->{1}{design_run_id} // '';
      my $p2 = $phases->{2};
      return unless $id =~ /\A$run\z/ && $p2 && $p2->{phase2a_locked}
          && ($p2->{status} // '') eq 'completed';
      my $key = join(' ', $case, sha256_hex($id), $p2->{receipt_scope} // '');
      print "$key\n" if $wanted{$case}{$key};
    };
  }
  closedir($dh);
}

# Run *after* the state engine releases the task lock. Collector output,
# timeout and exit status have no bearing on the native phase receipt.
sub flush {
  my ($task, $repo) = @_;
  return unless @events && -f $collector && ($ENV{T3_WORKFLOW_METRICS} // '') ne '0';
  local $?;
  local $SIG{PIPE} = 'IGNORE';
  eval {
    $task = abs_path($task) or return;
    if (!defined($repo) || !length($repo)) {
      open(my $git, '-|', 'git', '-C', $task, 'rev-parse', '--show-toplevel') or return;
      $repo = <$git>;
      close($git) or return;
      chomp($repo);
    }
    $repo = abs_path($repo) or return;
    my $case = _case_id($task, $repo);
    my $bytes = join('', map { encode_compact({%$_, case => $case}) . "\n" } @events);
    my $pid = open(my $pipe, '|-');
    return unless defined $pid;
    if (!$pid) {
      open(STDOUT, '>', File::Spec->devnull) or POSIX::_exit(1);
      open(STDERR, '>&', STDOUT) or POSIX::_exit(1);
      alarm 4;
      exec('python3', '-B', $collector, 'capture', '--repo', $repo) or POSIX::_exit(1);
    }
    my $sent = print {$pipe} $bytes;
    return unless close($pipe) && $sent;
    for my $marker (keys %pending) {
      unlink $marker if !-l $root && _safe_marker($marker);
    }
  };
}

1;
