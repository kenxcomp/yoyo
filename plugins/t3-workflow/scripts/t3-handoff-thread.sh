#!/usr/bin/env bash
# T3 thread discovery, delivery format and start-only model resolution.
# Sourced by t3-handoff.sh, which owns the parsed CLI flags and CMD_ARR.

resolve_t3_bin() {
  if [ -n "${T3_BIN:-}" ]; then
    if [ -x "$T3_BIN" ]; then
      printf '%s\n' "$T3_BIN"
      return 0
    fi
    die "T3_BIN='$T3_BIN' is not executable"
  fi
  if command -v t3 >/dev/null 2>&1; then
    command -v t3
    return 0
  fi
  for cand in "$HOME/.local/bin/t3" "/opt/homebrew/bin/t3" "/usr/local/bin/t3"; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  die "t3 CLI not found (checked PATH, ~/.local/bin/t3, /opt/homebrew/bin/t3, /usr/local/bin/t3). Install T3 Code CLI or run this handoff on the Mac host where T3 Code is installed."
}

# Run `t3 thread list --project <proj> --json` and fail with helpful diagnostics if server unreachable.
fetch_threads_json() {
  _t3="$1"
  _proj="$2"
  _bdir="$3"
  _out_file="$4"
  _err_file=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-err.XXXXXX") || die "cannot create temp file"
  if [ -n "$_bdir" ]; then
    "$_t3" thread list --base-dir "$_bdir" --project "$_proj" --json > "$_out_file" 2>"$_err_file"
  else
    "$_t3" thread list --project "$_proj" --json > "$_out_file" 2>"$_err_file"
  fi
  _rc=$?
  if [ "$_rc" -ne 0 ]; then
    _err_msg=$(cat "$_err_file" 2>/dev/null | tr '\r\n' ' ')
    rm -f "$_err_file"
    die "cannot reach T3 Code server via '$_t3 thread list --project $_proj --json' (exit $_rc: $_err_msg). Start /Applications/T3 Code (Beta).app or run 't3 service status' / 't3 up' on the Mac host."
  fi
  rm -f "$_err_file"
}

# Filter active top-level coordinator threads from t3 thread list JSON.
# Outputs key=value summary + CANDIDATE| lines.
analyze_coordinators() {
  _json_file="$1"
  _target_branch="$2"
  perl -MJSON::PP -MEncode -e '
    use strict; use warnings;
    my ($jf, $tb_raw) = @ARGV;
    my $tb = Encode::decode("UTF-8", $tb_raw // "");
    open my $fh, "<:raw", $jf or die "cannot read $jf: $!\n";
    local $/; my $raw = <$fh>;
    close $fh;
    my $arr = eval { JSON::PP->new->utf8->decode($raw) };
    die "invalid JSON from t3 thread list: $@\n" if $@ || ref($arr) ne "ARRAY";

    my @active_coords;
    for my $t (@$arr) {
      next unless ref($t) eq "HASH";
      next if $t->{settled};
      my $tid = $t->{threadId} // "";
      next unless length $tid;
      # Skip launched task cards (mcp:launch:*) and subagent threads
      next if $tid =~ /\Amcp:launch:/;
      next if defined($t->{relationshipToParent}) && $t->{relationshipToParent} ne "" && $t->{relationshipToParent} ne "fork";
      push @active_coords, $t;
    }

    my @matches;
    if (length $tb) {
      my $tb_lc = lc($tb);
      (my $tail = $tb_lc) =~ s{\A.*/}{};
      # Only use suffix token when it is specific enough (e.g. version like 1.6.0 or >= 4 chars and not generic main/master/dev)
      my %generic = map { $_ => 1 } qw(main master dev develop staging prod release beta alpha feat fix perf chore);
      my $use_tail = (length($tail) >= 4 && !$generic{$tail}) ? 1 : 0;

      for my $t (@active_coords) {
        my $title_lc = lc($t->{title} // "");
        my $matched = 0;
        if (index($title_lc, $tb_lc) >= 0) {
          $matched = 1;
        } elsif ($use_tail) {
          # Word/boundary-safe match so "1.5" does not match "1.5.2", while "1.6.0" matches "创建 1.6.0 功能分支"
          my $q = quotemeta($tail);
          if ($title_lc =~ /(?:^|[^A-Za-z0-9._-])$q(?:$|[^A-Za-z0-9._-])/) {
            $matched = 1;
          }
        }
        push @matches, $t if $matched;
      }
    }

    my $out = sub { print STDOUT Encode::encode("UTF-8", $_[0] . "\n"); };
    $out->("ACTIVE_COORDINATORS_COUNT=" . scalar(@active_coords));
    $out->("MATCH_COUNT=" . scalar(@matches));
    $out->("MATCH_THREAD_IDS=" . join(",", map { $_->{threadId} // "" } @matches));
    if (@matches == 1) {
      $out->("MATCH_THREAD_ID=" . ($matches[0]{threadId} // ""));
      $out->("MATCH_THREAD_TITLE=" . ($matches[0]{title} // ""));
      $out->("MATCH_THREAD_LINK=" . ($matches[0]{link} // ""));
    }
    my $show = length($tb) ? \@matches : \@active_coords;
    for my $t (@$show) {
      my $title = $t->{title} // ""; $title =~ s/[\r\n\t]+/ /g;
      $out->(sprintf("CANDIDATE|%s|%s|%s|%s",
        $t->{threadId} // "",
        $t->{status} // "",
        $title,
        $t->{link} // "",
      ));
    }
  ' -- "$_json_file" "$_target_branch" || die "failed to parse t3 thread list output"
}

# Build standardized handoff Markdown payload into a file.
build_handoff_payload() {
  _out_file="$1"
  _mode="$2"
  _source="$3"
  _project="$4"
  _target_branch="$5"
  _ui_sign_off="$6"
  _handoff_dir="$7"
  _artifacts_file="$8"
  _summary_file="$9"
  _decisions="${10}"
  _non_goals="${11}"

  {
    if [ "$_mode" = "start" ]; then
      printf '$t3-branch-coordinator\n\n'
    fi
    printf '<!-- T3_HANDOFF_V1 -->\n'
    printf '## 外部设计 / 方案交接（Handoff）\n'
    printf -- '- **HANDOFF_SOURCE**: `%s`\n' "$_source"
    printf -- '- **TARGET_PROJECT**: `%s`\n' "$_project"
    printf -- '- **TARGET_BRANCH**: `%s`\n' "${_target_branch:-待确认}"
    printf -- '- **UI_SIGN_OFF**: `%s`\n' "$_ui_sign_off"
    if [ -n "$_handoff_dir" ]; then
      printf -- '- **HANDOFF_DIR**: `%s`\n' "$_handoff_dir"
    fi
    printf '\n'

    if [ -s "$_artifacts_file" ]; then
      printf '### 定稿产物清单（绝对路径）\n'
      while IFS= read -r _ap; do
        [ -n "$_ap" ] || continue
        printf -- '- `%s`\n' "$_ap"
      done < "$_artifacts_file"
      printf '\n'
    fi

    if [ -s "$_summary_file" ]; then
      printf '### 需求与设计定稿摘要\n'
      cat "$_summary_file"
      printf '\n\n'
    fi

    if [ -n "$_decisions" ]; then
      printf '### 已确认的产品 / 交互决策\n%s\n\n' "$_decisions"
    fi

    if [ -n "$_non_goals" ]; then
      printf '### 明确 Non-goals\n%s\n\n' "$_non_goals"
    fi

    printf '### 统筹接手指令\n'
    if [ "$_ui_sign_off" = "completed" ]; then
      printf -- '- **UI 已在外部由用户拍板（`UI_SIGN_OFF=completed`）**：请直接读取并核验上述定稿产物绝对路径，**跳过 Step 2a 双模型 UI 出图**，进入 Step 2 风险路由确认与 Step 3 任务卡派发（并将上述定稿绝对路径原样透传进任务卡）。\n'
    elif [ "$_ui_sign_off" = "pending" ]; then
      printf -- '- **UI 尚待拍板（`UI_SIGN_OFF=pending`）**：请参考上述草稿继续执行 Step 2a UI 方案确认后再派发任务卡。\n'
    else
      printf -- '- 本次交接不涉及外部 UI 拍板跳过项，请按 `$t3-branch-coordinator` 标准流程核验后推进。\n'
    fi
    if [ "$_mode" = "start" ]; then
      printf -- '- 请按 `$t3-branch-coordinator` Step 0 绑定/确认目标分支 `%s`，完成代码核查与简短业务确认后派发任务卡。\n' "${_target_branch:-<TARGET_BRANCH>}"
    else
      printf -- '- 本消息已投递至当前活跃统筹线程，请结合既有分支绑定与账本直接接手评估并安排任务卡。\n'
    fi
  } > "$_out_file" || die "failed to write payload file $_out_file"
}

# Parse `t3 thread start --json` or `t3 thread send --json` output into THREAD_ID and THREAD_LINK.
parse_t3_dispatch_result() {
  _raw_file="$1"
  _fallback_tid="$2"
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($f, $fb) = @ARGV;
    open my $fh, "<:raw", $f or die "open $f: $!\n";
    local $/; my $raw = <$fh>;
    close $fh;
    $raw =~ s/^\s+|\s+$//g;
    my ($tid, $link) = ("", "");
    my $j = eval { JSON::PP->new->utf8->decode($raw) };
    if (!$@ && ref($j) eq "HASH") {
      $tid  = $j->{threadId} // $j->{id} // ($j->{thread} && ref($j->{thread}) eq "HASH" ? ($j->{thread}{threadId} // $j->{thread}{id} // "") : "");
      $link = $j->{link} // $j->{url} // ($j->{thread} && ref($j->{thread}) eq "HASH" ? ($j->{thread}{link} // $j->{thread}{url} // "") : "");
    } elsif (length($raw) && $raw !~ /\s/) {
      $tid = $raw;
    }
    $tid = $fb if !length($tid) && length($fb);
    print "THREAD_ID=$tid\n";
    print "THREAD_LINK=$link\n";
  ' -- "$_raw_file" "$_fallback_tid"
}

# Explicit identity flags bypass the whole saved target. When only options
# are supplied, replace the corresponding saved key, retaining other options.
append_start_model_args() {
  local provider="$PROVIDER_ARG" model="$MODEL_ARG" option="" selection="" opt
  if [ "$PROVIDER_EXPLICIT" -eq 0 ] && [ "$MODEL_EXPLICIT" -eq 0 ]; then
    if command -v python3 >/dev/null 2>&1; then
      selection=$(python3 -B "$PLUGIN_ROOT/model-settings/panel.py" handoff --repo "$PROJECT_ARG") ||
        die "cannot resolve HANDOFF model settings; check /t3-model-settings"
    elif [ -e "$HOME/.config/t3-workflow/model-settings.json" ]; then
      die "python3 is required for saved HANDOFF model settings"
    fi
    if [ -n "$selection" ]; then
      IFS=$'\t' read -r provider model option <<< "$selection"
      [ -n "$provider" ] && [ -n "$model" ] || die "missing HANDOFF provider or model"
    elif [ "${#OPTIONS_RAW[@]}" -eq 0 ]; then
      option="thought_level=high"
    fi
  fi

  CMD_ARR+=("--provider" "$provider" "--model" "$model")
  if [ "${#OPTIONS_RAW[@]}" -gt 0 ]; then
    for opt in "${OPTIONS_RAW[@]}"; do
      [ "${opt%%=*}" != "${option%%=*}" ] || option=""
      CMD_ARR+=("--option" "$opt")
    done
  fi
  if [ -n "$option" ]; then
    CMD_ARR+=("--option" "$option")
  fi
}
