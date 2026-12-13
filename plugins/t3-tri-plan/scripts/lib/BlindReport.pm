package BlindReport;
use strict;
use warnings;
use utf8;
use Exporter 'import';
use Digest::SHA qw(sha256_hex);
use Encode qw(encode decode FB_CROAK LEAVE_SRC);
use StrictJson qw(decode_strict_typed);

our @EXPORT_OK = qw(prepare_v2 freeze_v2 check_anonymous);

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

# Check decoded strings, including multiline bylines. Subject matter may itself
# be a provider SDK, a model setting or the blind-map implementation.
sub check_anonymous {
  my ($text) = @_;
  if (ref($text) eq 'ARRAY') {
    check_anonymous($_) for @$text;
    return;
  }
  if (ref($text) eq 'HASH') {
    check_anonymous($_) for values %$text;
    return;
  }
  return if ref $text;
  my $name = qr/(?:claude(?:agent)?|codex|gpt-?\d+|gemini|openai|anthropic|deepseek|antigravity)(?![a-z])/i;
  die "explicit attribution in blind material\n" if $text =~ /
    attribution\s+reveal |
    \b(?:blind[_-]?map|providerInstanceId|author|authored\s+by|generated\s+by)["']?\s*[:：=] |
    ^[\s\#>*_-]*(?:model|provider|模型|作者|供应商)\s*[:：=] |
    \b(?:authored|submitted)\s+by\s+\S |
    (?:\bI(?:\s+am|['’]m)|\bby|我是|作者是|作者为|由|(?:model|provider|模型|供应商)["']?\s*[:：=])\s*["']?$name |
    \bcandidate-[a-z]\s*(?:[:：=]|->|→|\bis\b|\bby\b|来自|由)\s*["']?$name |
    ^[\s\#>*_-]*(?:by\s+)?$name(?:[-.]\w+)*\s*$
  /imx;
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

sub freeze_v2 {
  my ($data, $raw, $axes) = @_;
  my $text = decode('UTF-8', $raw, FB_CROAK | LEAVE_SRC);
  check_anonymous($data);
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
    map { [$_->{id}, $_->{question}, join("\n", @{$_->{options}}), $_->{trade_offs}] }
      @{$data->{product_forks}}
  ]);
  $out .= table('产品决策', [qw(ID 选择 用户原答)], [
    map { [@$_{qw(fork_id chosen_option user_answer)}] } @{$data->{product_decisions}}
  ]);
  $data->{synthesis_body_markdown} = $out;
  $data->{receipt} = { raw_json => $text, sha256 => sha256_hex($raw) };
}

1;
