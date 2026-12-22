package BlindReport;
use strict;
use warnings;
use utf8;
use Exporter 'import';
use Digest::SHA qw(sha256_hex);
use Encode qw(encode decode FB_CROAK LEAVE_SRC);
use StrictJson qw(decode_strict_typed);

our $V3_DELIMITER = '<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>';
our @EXPORT_OK = qw(
  $V3_DELIMITER
  split_v3_raw
  prepare_v2
  prepare_blind_input
  freeze_v2
  freeze_v3
  check_anonymous
);

sub _find_v3_delimiters {
  my ($text) = @_;
  my @hits;
  while ($text =~ /(?:\A|\r?\n)\Q$V3_DELIMITER\E(?:\r?(?=\n)|\z)/g) {
    push @hits, [$-[0], $+[0]];
  }
  return @hits;
}

# Parse a raw v3 split payload: strict RFC 8259 JSON metadata (schema_version=3,
# without initial_design_markdown/synthesis_body_markdown/receipt), followed by
# exactly one standalone delimiter line and non-empty raw Markdown design body.
sub split_v3_raw {
  my ($raw) = @_;
  die "empty v3 input\n" unless defined $raw && length $raw;
  my $text = eval { decode('UTF-8', $raw, FB_CROAK | LEAVE_SRC) };
  die "invalid UTF-8 in v3 payload: $@\n" if $@;
  die "UTF-8 BOM is not allowed in v3 payload\n" if $text =~ /\A\x{FEFF}/;
  my @hits = _find_v3_delimiters($text);
  die "missing v3 delimiter '$V3_DELIMITER'\n" if @hits == 0;
  die "duplicate v3 delimiter '$V3_DELIMITER'\n" if @hits > 1;
  my $meta_text   = substr($text, 0, $hits[0][0]);
  my $design_text = substr($text, $hits[0][1]);
  $design_text =~ s/\A\n//;
  my $meta_bytes = encode('UTF-8', $meta_text, FB_CROAK | LEAVE_SRC);
  my $meta = decode_strict_typed($meta_bytes);
  die "v3 metadata must be a JSON object\n" unless $meta && $meta->[0] eq 'obj';
  my $version = $meta->[1]{schema_version};
  die "expected integer schema_version 3\n"
    unless $version && $version->[0] eq 'num' && $version->[2] && $version->[3] eq '3';
  die "v3 metadata must not include receipt\n" if exists $meta->[1]{receipt};
  die "v3 metadata must not include initial_design_markdown\n"
    if exists $meta->[1]{initial_design_markdown};
  die "v3 metadata must not include synthesis_body_markdown\n"
    if exists $meta->[1]{synthesis_body_markdown};
  die "v3 initial_design_markdown must be non-empty\n" unless $design_text =~ /\S/;
  return ($meta, $design_text);
}

# V2 is received as raw JSON on record-result, then the resulting canonical
# envelope is validated a second time on commit-phase2a. Always derive the
# latter from the original receipt, never trust a supplied report or mirror.
sub prepare_v2 {
  my ($root, $raw, $ingest) = @_;
  my $replay = exists $root->[1]{receipt};
  if ($replay) {
    die "receipt is reserved for canonical replay\n" if $ingest;
    my $receipt = $root->[1]{receipt};
    die "missing raw v2 receipt\n"
      unless $receipt->[0] eq 'obj' && ($receipt->[1]{raw_json} // [])->[0] eq 'str';
    $raw = encode('UTF-8', $receipt->[1]{raw_json}[1], FB_CROAK | LEAVE_SRC);
    $root = decode_strict_typed($raw);
  }
  my $version = $root->[0] eq 'obj' && $root->[1]{schema_version};
  die "expected integer schema_version 2\n"
    unless $version && $version->[0] eq 'num' && $version->[3] eq '2';
  return ($root, $raw, $replay);
}

# Dispatch raw v1/v2/v3 inputs and canonical v2/v3 replays without mutating
# original raw bytes. Returns ($version, $typed_root, $raw_bytes, $replay, $design_text).
sub prepare_blind_input {
  my ($input_bytes, $ingest) = @_;
  die "empty JSON input\n" unless defined $input_bytes && length $input_bytes;
  my $text = eval { decode('UTF-8', $input_bytes, FB_CROAK | LEAVE_SRC) };
  die "invalid UTF-8 in input: $@\n" if $@;
  die "UTF-8 BOM is not allowed in strict JSON\n" if $text =~ /\A\x{FEFF}/;

  my @hits = _find_v3_delimiters($text);
  if (@hits > 0) {
    my ($meta, $design_text) = split_v3_raw($input_bytes);
    return (3, $meta, $input_bytes, 0, $design_text);
  }
  die "malformed v3 delimiter line (surrounding whitespace)\n"
    if $text =~ /(?:^|\n)[ \t]*\Q$V3_DELIMITER\E[ \t]*\r?(?=\n|\z)/;

  my $root = decode_strict_typed($input_bytes);
  return (1, $root, $input_bytes, 0, undef)
    unless $root->[0] eq 'obj' && exists $root->[1]{schema_version};

  my $ver = $root->[1]{schema_version};
  die "expected integer schema_version 2 or 3\n"
    unless $ver && $ver->[0] eq 'num' && $ver->[2];

  if ($ver->[3] eq '2') {
    my ($v2_root, $raw, $replay) = prepare_v2($root, $input_bytes, $ingest);
    return (2, $v2_root, $raw, $replay, undef);
  }
  if ($ver->[3] eq '3') {
    die "raw v3 payload requires delimiter '$V3_DELIMITER' and initial_design_markdown section\n"
      unless exists $root->[1]{receipt};
    die "receipt is reserved for canonical replay\n" if $ingest;
    my $receipt = $root->[1]{receipt};
    die "missing raw v3 receipt\n"
      unless $receipt->[0] eq 'obj' && ($receipt->[1]{raw_payload} // [])->[0] eq 'str';
    my $raw = encode('UTF-8', $receipt->[1]{raw_payload}[1], FB_CROAK | LEAVE_SRC);
    my ($meta, $design_text) = split_v3_raw($raw);
    return (3, $meta, $raw, 1, $design_text);
  }
  die "expected integer schema_version 2 or 3\n";
}

my $ANON_NAME = qr/(?:claude(?:agent)?|codex|gpt-?\d+|gemini|openai|anthropic|deepseek|antigravity)(?![a-z])/i;
my $ANON_EXPLICIT = qr/
  \b(?:blind[_-]?map|providerInstanceId|author|authored\s+by|generated\s+by)["']?\s*[:：=] |
  ^[\s\#>*_-]*(?:model|provider|模型|供应商|作者)\s*[:：=] |
  \b(?:authored|submitted)\s+by\s+\S |
  (?:\bI(?:\s+am|['’]m)|\bby|我是|作者是|作者为|由|(?:model|provider|模型|供应商)["']?\s*[:：=])\s*["']?$ANON_NAME |
  \bcandidate-[a-z]\s*(?:[:：=]|->|→|\bis\b|\bby\b|来自|由)\s*["']?$ANON_NAME |
  ^[\s\#>*_-]*(?:by\s+)?$ANON_NAME(?:[-.]\w+)*\s*$
/imx;

# Check decoded strings, including multiline bylines. Subject matter may itself
# be a provider SDK, a model setting or the blind-map implementation.
sub check_anonymous {
  my ($text) = @_;
  if (ref($text) eq 'ARRAY') {
    check_anonymous($_) for @$text;
    my @strs = grep { defined($_) && !ref($_) } @$text;
    if (@strs > 1) {
      my $joined = join("\n", @strs);
      die "explicit attribution in blind material\n" if $joined =~ $ANON_EXPLICIT;
    }
    return;
  }
  if (ref($text) eq 'HASH') {
    check_anonymous($_) for values %$text;
    return;
  }
  return if ref $text;
  die "explicit attribution in blind material\n"
    if $text =~ /attribution[ \t]+reveal/i || $text =~ $ANON_EXPLICIT;
}

# Escape untrusted cells before introducing the renderer's own line breaks.
sub cell {
  my ($s) = @_;
  $s =~ s/([&<>|`*_\[\]\\~])/sprintf('&#%d;', ord($1))/ge;
  $s =~ s/\r\n|[\n\r\x{2028}\x{2029}]/<br>/g;
  $s =~ s/([\x00-\x1f\x7f])/sprintf('&#%d;', ord($1))/ge;
  return $s;
}

sub table {
  my ($title, $headers, $rows) = @_;
  my $out = "## $title\n\n";
  return $out . "—\n\n" unless @$rows;
  $out .= '| ' . join(' | ', @$headers) . " |\n";
  $out .= '| ' . join(' | ', ('---') x @$headers) . " |\n";
  for my $row (@$rows) {
    $out .= '| ' . join(' | ', map { cell($_) } @$row) . " |\n";
  }
  return "$out\n";
}

# NOTE: `plugins/t3-workflow/benchmarks/synthesis-en.md` pins the exact English
# output of this renderer for `fixtures/blind-v2.json` — keep it in sync and run
# `python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks` on changes.
sub _render_synthesis_body {
  my ($data, $axes) = @_;
  my @slots = sort map { $_->{slot} } @{$data->{candidate_set}};
  my $out = "# Blind Synthesis Report\n\n";
  $out .= table('Primary Winner', [qw(Candidate Rationale)], [[@$data{qw(primary_winner winner_rationale)}]]);
  $out .= table('Candidate Summary', [qw(Candidate SHA-256)], [
    map { [@$_{qw(slot sha256)}] } sort { $a->{slot} cmp $b->{slot} } @{$data->{candidate_set}}
  ]);
  $out .= table('Fact Checks', [qw(ID Candidate Claim Status Evidence)], [
    map { [@$_{qw(id candidate_slot claim status file_line_evidence)}] } @{$data->{fact_checks}}
  ]);
  my @matrix;
  for my $axis (@$axes) {
    my $row = $data->{axis_matrix}{$axis};
    push @matrix, [$axis, map { "$row->{$_}{rating} — $row->{$_}{evidence_note}" } @slots];
  }
  $out .= table('12-Axis Comparison', ['Axis', @slots], \@matrix);
  $out .= table('Eliminated Candidates', [qw(Candidate Rationale)], [
    map { [@$_{qw(slot rationale)}] } @{$data->{eliminated}}
  ]);
  $out .= table('Surgical Cherry-Picks', ['Source', 'Gap Addressed', 'Evidence ID', 'Quote', 'Compatible'], [
    map { [@$_{qw(source_slot gap_description evidence_fact_check_id evidence_quote)}, 'true'] }
      @{$data->{cherry_picks}}
  ]);
  $out .= table('Rejected Ideas', [qw(Source Idea Reason)], [
    map { [@$_{qw(source_slot idea reason)}] } @{$data->{rejected_ideas}}
  ]);
  $out .= table('Open Product Forks', [qw(ID Question Options Trade-offs)], [
    map {
      my $to = ref($_->{trade_offs}) eq 'ARRAY' ? join("\n", @{$_->{trade_offs}}) : $_->{trade_offs};
      [$_->{id}, $_->{question}, join("\n", @{$_->{options}}), $to]
    } @{$data->{product_forks}}
  ]);
  $out .= table('Product Decisions', ['ID', 'Selected', 'User Answer'], [
    map { [@$_{qw(fork_id chosen_option user_answer)}] } @{$data->{product_decisions}}
  ]);
  return $out;
}

sub _render_synthesis_body_legacy {
  my ($data, $axes) = @_;
  my @slots = sort map { $_->{slot} } @{$data->{candidate_set}};
  my $out = "# 盲审综合报告\n\n";
  $out .= table('胜出方案', [qw(候选 理由)], [[@$data{qw(primary_winner winner_rationale)}]]);
  $out .= table('候选摘要', [qw(候选 SHA-256)], [
    map { [@$_{qw(slot sha256)}] } sort { $a->{slot} cmp $b->{slot} } @{$data->{candidate_set}}
  ]);
  $out .= table('事实核验', [qw(ID 候选 主张 状态 证据)], [
    map { [@$_{qw(id candidate_slot claim status file_line_evidence)}] } @{$data->{fact_checks}}
  ]);
  my @matrix;
  for my $axis (@$axes) {
    my $row = $data->{axis_matrix}{$axis};
    push @matrix, [$axis, map { "$row->{$_}{rating} — $row->{$_}{evidence_note}" } @slots];
  }
  $out .= table('十二维比较', ['维度', @slots], \@matrix);
  $out .= table('未选方案', [qw(候选 原因)], [
    map { [@$_{qw(slot rationale)}] } @{$data->{eliminated}}
  ]);
  $out .= table('采纳项', [qw(来源 补足缺口 证据ID 引文 与胜出架构兼容)], [
    map { [@$_{qw(source_slot gap_description evidence_fact_check_id evidence_quote)}, 'true'] }
      @{$data->{cherry_picks}}
  ]);
  $out .= table('未采纳项', [qw(来源 建议 原因)], [
    map { [@$_{qw(source_slot idea reason)}] } @{$data->{rejected_ideas}}
  ]);
  $out .= table('待决问题', [qw(ID 问题 选项 取舍)], [
    map {
      my $to = ref($_->{trade_offs}) eq 'ARRAY' ? join("\n", @{$_->{trade_offs}}) : $_->{trade_offs};
      [$_->{id}, $_->{question}, join("\n", @{$_->{options}}), $to]
    } @{$data->{product_forks}}
  ]);
  $out .= table('产品决策', [qw(ID 选择 用户原答)], [
    map { [@$_{qw(fork_id chosen_option user_answer)}] } @{$data->{product_decisions}}
  ]);
  return $out;
}

sub freeze_v2 {
  my ($data, $raw, $axes, $legacy) = @_;
  my $text = decode('UTF-8', $raw, FB_CROAK | LEAVE_SRC);
  check_anonymous($data);
  $data->{synthesis_body_markdown} = $legacy
    ? _render_synthesis_body_legacy($data, $axes)
    : _render_synthesis_body($data, $axes);
  $data->{receipt} = { raw_json => $text, sha256 => sha256_hex($raw) };
}

sub freeze_v3 {
  my ($data, $design_text, $raw, $axes, $legacy) = @_;
  my $text = decode('UTF-8', $raw, FB_CROAK | LEAVE_SRC);
  $data->{initial_design_markdown} = $design_text;
  check_anonymous($data);
  $data->{synthesis_body_markdown} = $legacy
    ? _render_synthesis_body_legacy($data, $axes)
    : _render_synthesis_body($data, $axes);
  $data->{receipt} = { raw_payload => $text, sha256 => sha256_hex($raw) };
}

1;
