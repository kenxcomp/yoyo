#!/usr/bin/env perl
# Parent-only projection from a freshly claimed slot. Never send the state
# files, model targets or parent history to a child.
use strict;
use warnings;
use FindBin qw($Bin);
use lib "$Bin/lib";
use Cwd qw(abs_path);
use File::Spec ();
use Encode qw(encode decode FB_CROAK LEAVE_SRC);
use Fcntl qw(:flock O_RDONLY O_NOFOLLOW);
use StrictJson qw(load_json_file load_json_file_typed decode_strict unwrap_typed encode_compact);
use TriTx qw(ensure_no_symlink_components read_raw_file sha256_bytes compute_worktree_fp compare_worktree_fp);
use BlindReport qw(check_anonymous split_v3_raw);

my %arg;
while (@ARGV) {
  my $name = shift;
  if ($name =~ /\A--(forks|verify)\z/ && !exists $arg{mode}) {
    $arg{mode} = $1;
    next;
  }
  die "invalid or repeated flag\n"
    unless $name =~ /^--(repo|task|marker|decisions|judge-protocol)\z/ && @ARGV && !exists $arg{$1};
  $arg{$1} = shift;
}
die "usage: blind-role.pl --repo ROOT --task TASK --marker CLAIM [--decisions FILE] [--judge-protocol v2|v3] [--forks | --verify]\n"
  unless $arg{repo} && $arg{task} && $arg{marker};
my $marker = $arg{marker};
my ($rid, $gen, $og, $slot, $att, $cid) = $marker =~
  /\A\[tri-plan:(run-(?:p1|p2a)-\d+-\d+-\d+):g(\d+):og(\d+):(candidate-[a-z]|judge):a([1-9]\d*):cid(tri-[a-f0-9]{24})\]\z/;
die "invalid marker\n" unless $rid &&
  $cid eq 'tri-' . substr(sha256_bytes("$rid:$gen:$og:$slot:a$att"), 0, 24);

my $repo = abs_path($arg{repo}) // die "invalid repo\n";
my $task = abs_path($arg{task}) // die "invalid task\n";
die "invalid task directory\n" if -l $arg{task} || !-d $task;
ensure_no_symlink_components($repo, $task);
open(my $git, '-|', 'git', '-C', $task, 'rev-parse', '--show-toplevel') or die "git unavailable\n";
my $root = <$git>;
close($git) or die "not a worktree\n";
chomp $root;
die "wrong worktree\n" unless abs_path($root) eq $repo;
my $rel = decode('UTF-8', File::Spec->abs2rel($task, $repo), FB_CROAK | LEAVE_SRC);
die "invalid task path\n" if $rel eq '.' || $rel =~ /[\x00-\x1f]/;
my $plans = "$task/research/plans";

sub checked {
  my ($path) = @_;
  ensure_no_symlink_components($task, $path);
  die "missing or unreadable planning input\n" unless -f $path && -r $path;
  return $path;
}

# Never initialize or replay state here. The normal state commands own recovery.
sysopen(my $lock, checked("$plans/.tri-plan.lock"), O_RDONLY | O_NOFOLLOW)
  or die "missing task lock\n";
flock($lock, LOCK_SH) or die "cannot lock task\n";
die "recover pending transaction before dispatch\n"
  if -e "$plans/.pending.tx.json" || -l "$plans/.pending.tx.json";
my $state = load_json_file(checked("$plans/planning-state.json"));
my $run = load_json_file(checked("$plans/active-run.json"));
my $s = $run->{slots}{$slot};
my $judge = $slot eq 'judge';
my $mode = $arg{mode} // 'dispatch';
if (exists $arg{'judge-protocol'}) {
  die "judge-protocol only for judge\n" unless $judge;
  die "invalid judge-protocol\n" unless $arg{'judge-protocol'} =~ /\Av[23]\z/;
}
my $expected = { forks => 'completed_forks_pending', verify => 'completed_valid',
                 dispatch => 'dispatching' }->{$mode};
die "stale or mismatched slot\n"
  unless $run->{status} eq 'active' && $run->{run_id} eq $rid
  && $run->{phase} eq ($judge ? 'phase2-judge' : 'phase1-design')
  && $run->{generation} eq $gen && $state->{generation} eq $gen
  && $run->{owner_generation} eq $og && $state->{owner_generation} eq $og
  && $s && $s->{slot} eq $slot && $s->{attempt} eq $att && $s->{state} eq $expected
  && $s->{client_request_id} eq $cid && $s->{correlation_marker} eq $marker;

sub pinned {
  my ($path, $digest, $anonymous) = @_;
  my $raw = read_raw_file(checked($path));
  die "input digest mismatch\n" unless sha256_bytes($raw) eq $digest;
  check_anonymous(decode('UTF-8', $raw, FB_CROAK | LEAVE_SRC)) if $anonymous;
}

my $inputs = $run->{input_manifest};
my $prd = $inputs->{prd_sha256};
die "stale PRD\n" unless $prd eq $state->{effective_prd_sha256};
pinned("$task/prd.md", $prd, 0);
my $header = { prd => "$rel/prd.md", sha256 => $prd };
if ($judge) {
  my $candidates = $inputs->{candidates};
  my $manifest = "research/plans/runs/$rid/candidates-manifest.json";
  my $p1 = $state->{phases}{1};
  die "stale candidates\n"
    unless ref($candidates) eq 'HASH' && keys %$candidates
    && $p1->{status} eq 'completed' && !$state->{phases}{2}{phase2a_locked}
    && $run->{candidates_manifest_rel} eq $manifest
    && encode_compact($candidates) eq encode_compact($p1->{candidates})
    && encode_compact($candidates) eq encode_compact(load_json_file(checked("$task/$manifest")));
  $header->{candidate_dir} = "$rel/research/plans/candidates";
  for my $name (sort keys %$candidates) {
    die "invalid slot\n" unless $name =~ /\Acandidate-[a-z]\z/;
    # Keep raw OS paths separate from decoded JSON strings.
    pinned("$plans/candidates/" . encode('UTF-8', "$name.md"), $candidates->{$name}, 1);
    push @{$header->{candidate_set}}, {slot => $name, sha256 => $candidates->{$name}};
  }
}
if (exists $arg{decisions}) {
  die "decisions only for a fresh judge retry\n" unless $judge && $att > 1;
  my $file = $arg{decisions};
  die "missing decision input\n" unless -f $file && !-l $file;
  my $list = load_json_file_typed($file);
  die "expected product_decisions array\n" unless $list->[0] eq 'arr' && @{$list->[1]};
  my %seen;
  for my $item (@{$list->[1]}) {
    die "unexpected decision properties\n" unless $item->[0] eq 'obj' && keys(%{$item->[1]}) == 3;
    for my $key (qw(fork_id chosen_option user_answer)) {
      my $v = $item->[1]{$key};
      die "invalid decision field\n" unless $v && $v->[0] eq 'str' && $v->[1] =~ /\S/;
      check_anonymous($v->[1]);
    }
    die "duplicate decision\n" if $seen{$item->[1]{fork_id}[1]}++;
  }
  $header->{product_decisions} = unwrap_typed($list);
}

sub verified_reply {
  my ($bytes, $expected_sha) = @_;
  my $result = decode_strict($bytes);
  my $receipt = delete $result->{receipt};
  my $ver = $result->{schema_version} // '';
  die "expected v2 or v3 receipt\n"
    unless ($ver eq '2' || $ver eq '3') && ref($receipt) eq 'HASH';
  if ($ver eq '2') {
    die "expected v2 receipt\n"
      unless keys(%$receipt) == 2 && defined $receipt->{raw_json} && defined $receipt->{sha256};
    my $raw = encode('UTF-8', $receipt->{raw_json}, FB_CROAK | LEAVE_SRC);
    my $sha = sha256_bytes($raw);
    die "unexpected raw receipt\n" unless $sha eq $receipt->{sha256}
      && (!defined $expected_sha || $sha eq $expected_sha);
    delete $result->{synthesis_body_markdown};
    die "receipt mirror mismatch\n" unless encode_compact($result) eq encode_compact(decode_strict($raw));
  } else {
    die "expected v3 receipt\n"
      unless keys(%$receipt) == 2 && defined $receipt->{raw_payload} && defined $receipt->{sha256};
    my $raw = encode('UTF-8', $receipt->{raw_payload}, FB_CROAK | LEAVE_SRC);
    my $sha = sha256_bytes($raw);
    die "unexpected raw receipt\n" unless $sha eq $receipt->{sha256}
      && (!defined $expected_sha || $sha eq $expected_sha);
    delete $result->{synthesis_body_markdown};
    my ($meta_typed, $design_text) = split_v3_raw($raw);
    my $reconstructed = unwrap_typed($meta_typed);
    $reconstructed->{initial_design_markdown} = $design_text;
    die "receipt mirror mismatch\n" unless encode_compact($result) eq encode_compact($reconstructed);
  }
  my %pins = map { $_->{slot} => $_->{sha256} } @{$result->{candidate_set}};
  die "unrelated judge receipt\n" unless encode_compact(\%pins) eq encode_compact($inputs->{candidates});
  return $result;
}

# claim-slot replaces the slot's result pointer. The immutable attempt files
# survive retries, including intervening failed, invalid or cancelled calls.
sub previous_forks {
  my ($answers) = @_;
  my $dir = "$plans/runs/$rid/results";
  # The engine retains the last raw digest across claims without a reply.
  my $last_raw = $mode eq 'dispatch' ? $s->{raw_input_sha256} : undef;
  return unless defined $last_raw || -e $dir || -l $dir;
  ensure_no_symlink_components($task, $dir);
  opendir(my $dh, $dir) or die "cannot read prior receipts\n";
  my %results;
  while (defined(my $entry = readdir($dh))) {
    next unless $entry =~ /\Ajudge-a([1-9]\d*)-([0-9a-f]{16})\.(json|invalid\.txt)\z/;
    my ($n, $sha, $ext) = ($1, $2, $3);
    next if $n >= $att;
    die "ambiguous prior receipt\n" if exists $results{$n};
    $results{$n} = {name => $entry, digest => $sha, invalid => $ext eq 'invalid.txt'};
  }
  closedir($dh) or die "cannot close prior receipts\n";
  die "missing prior receipt\n" if defined $last_raw && !keys %results;

  my @attempts = sort { $a <=> $b } keys %results;
  my %answered;
  my @context;
  my $prior_proto;
  for my $n (@attempts) {
    my $entry = $results{$n};
    next if $entry->{invalid} && $n != $attempts[-1];
    my $bytes = read_raw_file(checked("$dir/$entry->{name}"));
    my $sha = sha256_bytes($bytes);
    die "modified prior receipt\n" unless substr($sha, 0, 16) eq $entry->{digest};
    my $expected = $n == $attempts[-1] ? $last_raw : undef;
    if ($entry->{invalid}) {
      die "unexpected invalid attempt\n" if defined $expected && $sha ne $expected;
      next;
    }
    my $prior = verified_reply($bytes, $expected);
    $prior_proto = 'v' . $prior->{schema_version};
    die "expected pending v2/v3 judgment\n" unless ref($prior->{product_forks}) eq 'ARRAY' && @{$prior->{product_forks}}
      && ref($prior->{product_decisions}) eq 'ARRAY';
    my %echo = map { $_->{fork_id} => $_ } @{$prior->{product_decisions}};
    die "changed prior decisions\n" unless encode_compact(\%answered) eq encode_compact(\%echo);
    for my $fork (@{$prior->{product_forks}}) {
      my $id = $fork->{id};
      my $answer = delete $answers->{$id} or die "missing product decision\n";
      my $choice = $answer->{chosen_option};
      my $opts = $fork->{options};
      my @matched = grep { $choice eq $opts->[$_] || $choice eq 'Option ' . ($_ + 1) } 0 .. $#$opts;
      die "unknown or ambiguous product option\n" unless @matched == 1;
      $answered{$id} = $answer;
      # A fresh judge cannot interpret "Option 1" alone. Carry only the
      # approved question and selected text, never an earlier judgment.
      push @context, {fork_id => $id, question => $fork->{question}, selected => $opts->[$matched[0]]};
    }
  }
  check_anonymous(\@context);
  return (\@context, $prior_proto);
}

my $inherited_proto;
if ($judge && $att > 1) {
  my %answers = map { $_->{fork_id} => $_ } @{$header->{product_decisions} // []};
  my ($context, $prior_proto) = previous_forks(\%answers);
  die "unknown product decision\n" if keys %answers;
  $header->{decision_context} = $context if $context && @$context;
  $inherited_proto = $prior_proto if defined $prior_proto;
}
my $drift = compare_worktree_fp($run->{worktree_fp_start}, compute_worktree_fp($repo, $rel), {});
die "worktree changed since prepare\n" if @$drift;
binmode STDOUT, ':raw';
if ($mode ne 'dispatch') {
  die "judge result required\n" unless $judge;
  my $sha = $s->{result_sha256};
  die "invalid result digest\n" unless $sha =~ /\A[0-9a-f]{64}\z/;
  my $file = "research/plans/runs/$rid/results/judge-a$att-" . substr($sha, 0, 16) . ".json";
  die "unexpected result file\n" unless $file eq $s->{result_file};
  my $bytes = read_raw_file(checked("$task/" . encode('UTF-8', $file)));
  die "modified result\n" unless sha256_bytes($bytes) eq $sha;
  die "missing raw digest\n" unless defined $s->{raw_input_sha256};
  my $result = verified_reply($bytes, $s->{raw_input_sha256});
  die "decision mismatch\n" unless encode_compact($result->{product_decisions})
    eq encode_compact($header->{product_decisions} // []);
  my $forks = $result->{product_forks};
  if ($mode eq 'verify') {
    die "unresolved forks\n" unless ref($forks) eq 'ARRAY' && !@$forks;
    print "VERIFIED=1\nRESULT_SHA256=$sha\n" or die "cannot write result\n";
    exit;
  }
  die "missing pending forks\n" unless ref($forks) eq 'ARRAY' && @$forks;
  check_anonymous($forks);
  print encode_compact($forks), "\n" or die "cannot write forks\n";
  exit;
}
my $judge_proto = $arg{'judge-protocol'} // $inherited_proto // 'v3';
my $prompt = $judge
  ? ($judge_proto eq 'v2' ? 'blind-judge-v2-prompt.md' : 'blind-judge-v3-prompt.md')
  : 'blind-design-prompt.md';
my $body = read_raw_file("$Bin/../references/$prompt");
die "missing role prompt\n" unless length $body;
print "$marker\n", encode_compact($header), "\n", $body or die "cannot write prompt\n";
