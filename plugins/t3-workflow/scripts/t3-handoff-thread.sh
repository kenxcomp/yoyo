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

# Resolve local git repo root (if any) from --project, T3_HANDOFF_REPO, or thread list metadata.
resolve_handoff_repo_root() {
  _proj="$1"
  _json_file="${2:-}"
  if [ -n "$_proj" ] && [ -d "$_proj" ]; then
    if git -C "$_proj" rev-parse --git-common-dir >/dev/null 2>&1; then
      (cd "$_proj" && pwd -P)
      return 0
    fi
  fi
  if [ -n "${T3_HANDOFF_REPO:-}" ] && [ -d "$T3_HANDOFF_REPO" ]; then
    if git -C "$T3_HANDOFF_REPO" rev-parse --git-common-dir >/dev/null 2>&1; then
      (cd "$T3_HANDOFF_REPO" && pwd -P)
      return 0
    fi
  fi
  if [ -n "$_json_file" ] && [ -f "$_json_file" ]; then
    _from_json=$(perl -MJSON::PP -e '
      use strict; use warnings;
      open my $fh, "<:raw", $ARGV[0] or exit 0;
      local $/; my $raw = <$fh>; close $fh;
      my $arr = eval { JSON::PP->new->utf8->decode($raw) };
      exit 0 if $@ || ref($arr) ne "ARRAY";
      for my $t (@$arr) {
        next unless ref($t) eq "HASH";
        for my $k (qw(projectPath workspacePath cwd worktreePath repoPath)) {
          my $p = $t->{$k};
          if (defined $p && !ref($p) && length($p) && -d $p) {
            print "$p\n";
            exit 0;
          }
        }
      }
    ' -- "$_json_file" 2>/dev/null || true)
    if [ -n "$_from_json" ] && git -C "$_from_json" rev-parse --git-common-dir >/dev/null 2>&1; then
      (cd "$_from_json" && pwd -P)
      return 0
    fi
  fi
  return 1
}

# Read-only projection of single-authoritative groups/*.json via t3-flow.py group board (I-14).
# Fails closed (exit 2) if any group file is corrupt or unreadable.
load_group_projection_json() {
  _repo_root="$1"
  _out_json="$2"
  _common=$(git -C "$_repo_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
  if [ -z "$_common" ]; then
    _common=$(git -C "$_repo_root" rev-parse --git-common-dir 2>/dev/null || true)
    case "$_common" in /*) ;; *) [ -n "$_common" ] && _common="$_repo_root/$_common" ;; esac
  fi
  if [ -z "$_common" ] || [ ! -d "$_common/t3-project-groups-v1/groups" ]; then
    printf '{"groups":[],"count":0,"excludedWorkers":[]}\n' > "$_out_json"
    return 0
  fi
  _err_f=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-grp-err.XXXXXX") || die "cannot create temp file"
  if ! (cd "$_repo_root" && python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" group board --json) > "$_out_json" 2>"$_err_f"; then
    _emsg=$(cat "$_err_f" 2>/dev/null | tr '\r\n' ' ')
    rm -f "$_err_f"
    die "corrupt or unreadable project group state in $_common/t3-project-groups-v1/groups (failing closed, refusing auto-dispatch/legacy fallback): $_emsg"
  fi
  rm -f "$_err_f"
}

# Validate an explicit --thread-id against group projection (cannot bypass Dispatcher/worker exclusions, I-14, C6/C14).
verify_explicit_thread_target() {
  _proj="$1"
  _tid="$2"
  _threads_json="${3:-}"
  _repo_root=$(resolve_handoff_repo_root "$_proj" "$_threads_json" 2>/dev/null || true)
  if [ -z "$_repo_root" ]; then
    if [ -n "$_proj" ] && [ ! -d "$_proj" ]; then
      die "cannot resolve local git repository for opaque --project '$_proj' (pass local repo path or set T3_HANDOFF_REPO so Project Group Dispatcher/worker exclusions can be verified)"
    fi
    return 0
  fi
  _grp_json=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-grp-exp.XXXXXX") || die "cannot create temp file"
  load_group_projection_json "$_repo_root" "$_grp_json"
  _common=$(git -C "$_repo_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || git -C "$_repo_root" rev-parse --git-common-dir 2>/dev/null || true)
  case "$_common" in /*) ;; *) [ -n "$_common" ] && _common="$_repo_root/$_common" ;; esac
  perl -MJSON::PP -e '
    use strict; use warnings;
    my ($gf, $tid, $common) = @ARGV;
    open my $fh, "<:raw", $gf or die "read $gf: $!\n";
    local $/; my $raw = <$fh>; close $fh;
    my $doc = JSON::PP->new->utf8->decode($raw);
    for my $g (@{$doc->{groups} || []}) {
      my $gid = $g->{groupId} // "";
      my $lead = $g->{leadThreadId} // "";
      if (($g->{activeDispatcherThreadId} // "") eq $tid) {
        die "refusing --thread-id $tid: thread is active Dispatcher for group $gid (use main window lead $lead)\n";
      }
      for my $rd (@{$g->{retiredDispatchers} || []}) {
        if ($rd eq $tid) {
          die "refusing --thread-id $tid: thread is retired Dispatcher for group $gid (use main window lead $lead)\n";
        }
      }
      for my $wk (@{$g->{excludedWorkerThreadIds} || []}) {
        if (defined $wk && $wk eq $tid) {
          die "refusing --thread-id $tid: thread is registered worker for group $gid (use main window lead $lead)\n";
        }
      }
      for my $t (values %{$g->{tasks} || {}}) {
        next unless ref($t) eq "HASH";
        for my $wk ($t->{workerThreadId}, $t->{remoteThreadId}, ($t->{cleanupIntent} && ref($t->{cleanupIntent}) eq "HASH" ? $t->{cleanupIntent}{workerThreadId} : undef)) {
          if (defined $wk && $wk eq $tid) {
            die "refusing --thread-id $tid: thread is registered worker for group $gid (use main window lead $lead)\n";
          }
        }
      }
    }
    if (length($common) && -d "$common/t3-flow-v1" && opendir(my $fdh, "$common/t3-flow-v1")) {
      my @fnames = sort grep { /\.json\z/ && $_ ne "." && $_ ne ".." } readdir($fdh);
      closedir($fdh);
      for my $fname (@fnames) {
        my $ff = "$common/t3-flow-v1/$fname";
        next if -l $ff || !-f $ff;
        open my $ffh, "<:raw", $ff or next;
        local $/; my $fraw = <$ffh>; close $ffh;
        my $fd = eval { JSON::PP->new->utf8->decode($fraw) };
        next unless ref($fd) eq "HASH" && ($fd->{version} // 0) == 2;
        if (($fd->{thread} // "") eq $tid) {
          die "refusing --thread-id $tid: thread is bound grouped worker in t3-flow-v1\n";
        }
      }
    }
  ' -- "$_grp_json" "$_tid" "$_common" || {
    _rc=$?
    rm -f "$_grp_json"
    exit 2
  }
  rm -f "$_grp_json"
}

# Filter active top-level coordinator threads from t3 thread list JSON + single-authoritative groups/*.json (I-14).
# Outputs key=value summary + CANDIDATE| lines.
analyze_coordinators() {
  _json_file="$1"
  _target_branch="$2"
  _proj_arg="${3:-${PROJECT_ARG:-}}"
  _target_stream="${4:-${TARGET_STREAM_ARG:-}}"
  _repo_root=$(resolve_handoff_repo_root "$_proj_arg" "$_json_file" 2>/dev/null || true)
  _grp_json=$(mktemp "${TMPDIR:-/tmp}/t3-handoff-grp.XXXXXX") || die "cannot create temp file"
  _common=""
  if [ -n "$_repo_root" ]; then
    load_group_projection_json "$_repo_root" "$_grp_json"
    _common=$(git -C "$_repo_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || git -C "$_repo_root" rev-parse --git-common-dir 2>/dev/null || true)
    case "$_common" in /*) ;; *) [ -n "$_common" ] && _common="$_repo_root/$_common" ;; esac
  else
    if [ -n "$_proj_arg" ] && [ ! -d "$_proj_arg" ]; then
      rm -f "$_grp_json"
      die "cannot resolve local git repository for opaque --project '$_proj_arg' (pass local repo path or set T3_HANDOFF_REPO so Project Group projection can be verified)"
    fi
    printf '{"groups":[],"count":0}\n' > "$_grp_json"
  fi
  perl -MJSON::PP -MEncode -MDigest::SHA=sha256_hex -e '
    use strict; use warnings;
    my ($jf, $tb_raw, $gf, $common, $stream_raw) = @ARGV;
    my $tb = Encode::decode("UTF-8", $tb_raw // "");
    my $stream = Encode::decode("UTF-8", $stream_raw // "");
    $stream =~ s/^\s+|\s+$//g;
    open my $fh, "<:raw", $jf or die "cannot read $jf: $!\n";
    local $/; my $raw = <$fh>;
    close $fh;
    my $arr = eval { JSON::PP->new->utf8->decode($raw) };
    die "invalid JSON from t3 thread list: $@\n" if $@ || ref($arr) ne "ARRAY";

    open my $gfh, "<:raw", $gf or die "cannot read $gf: $!\n";
    local $/; my $graw = <$gfh>;
    close $gfh;
    my $gdoc = eval { JSON::PP->new->utf8->decode($graw) };
    die "invalid group projection JSON: $@\n" if $@ || ref($gdoc) ne "HASH";

    my (%excluded, %groups_by_ref, @active_groups, %lead_group);
    for my $g (@{$gdoc->{groups} || []}) {
      next unless ref($g) eq "HASH";
      my $disp = $g->{activeDispatcherThreadId} // "";
      $excluded{$disp} = 1 if length($disp);
      for my $rd (@{$g->{retiredDispatchers} || []}) {
        $excluded{$rd} = 1 if defined $rd && length($rd);
      }
      for my $wk (@{$g->{excludedWorkerThreadIds} || []}) {
        $excluded{$wk} = 1 if defined $wk && length($wk);
      }
      for my $t (values %{$g->{tasks} || {}}) {
        next unless ref($t) eq "HASH";
        for my $wk ($t->{workerThreadId}, $t->{remoteThreadId}, ($t->{cleanupIntent} && ref($t->{cleanupIntent}) eq "HASH" ? $t->{cleanupIntent}{workerThreadId} : undef)) {
          $excluded{$wk} = 1 if defined $wk && length($wk);
        }
      }
      if (($g->{status} // "active") eq "active") {
        my $tref = $g->{targetRef} // "";
        my $lead = $g->{leadThreadId} // "";
        push @{$groups_by_ref{$tref}}, $g if length($tref);
        push @active_groups, $g;
        $lead_group{$lead} = $g if length($lead);
      }
    }
    if (length($common) && -d "$common/t3-flow-v1" && opendir(my $fdh, "$common/t3-flow-v1")) {
      my @fnames = sort grep { /\.json\z/ && $_ ne "." && $_ ne ".." } readdir($fdh);
      closedir($fdh);
      for my $fname (@fnames) {
        my $ff = "$common/t3-flow-v1/$fname";
        next if -l $ff || !-f $ff;
        open my $ffh, "<:raw", $ff or next;
        local $/; my $fraw = <$ffh>; close $ffh;
        my $fd = eval { JSON::PP->new->utf8->decode($fraw) };
        next unless ref($fd) eq "HASH" && ($fd->{version} // 0) == 2;
        my $wt = $fd->{thread} // "";
        $excluded{$wt} = 1 if length($wt);
      }
    }

    my (%by_tid, @active_coords);
    for my $t (@$arr) {
      next unless ref($t) eq "HASH";
      my $tid = $t->{threadId} // "";
      next unless length $tid;
      $by_tid{$tid} = $t;
      next if $t->{settled};
      next if $excluded{$tid};
      # Skip launched task cards (mcp:launch:*) and subagent threads
      next if $tid =~ /\Amcp:launch:/;
      next if defined($t->{relationshipToParent}) && $t->{relationshipToParent} ne "" && $t->{relationshipToParent} ne "fork";
      push @active_coords, $t;
    }

    my @matches;
    my $norm_ref = "";
    if (length $tb) {
      $tb =~ s/\A\s+|\s+\z//gu;
      $norm_ref = ($tb =~ m{\Arefs/}) ? $tb : "refs/heads/$tb";
    }
    my $push_group_lead = sub {
      my ($g) = @_;
      my $lead = $g->{leadThreadId} // "";
      return unless length($lead) && !$excluded{$lead};
      my $gst = $g->{stream} // "";
      my $gref = $g->{targetRef} // $norm_ref;
      my $label = length($gst)
        ? "[Group " . ($g->{groupId} // "") . " · $gst] $gref"
        : "[Group " . ($g->{groupId} // "") . "] $gref";
      if (exists $by_tid{$lead}) {
        return if $by_tid{$lead}{settled};
        my %copy = %{$by_tid{$lead}};
        if (length($gst) && index(lc($copy{title} // ""), lc($gst)) < 0) {
          $copy{title} = ($copy{title} // "") . " [stream:$gst]";
        }
        push @matches, \%copy;
      } else {
        push @matches, {
          threadId => $lead,
          title    => $label,
          link     => ($g->{leadLink} // ""),
          status   => "idle",
        };
      }
    };
    # Parse ONLY the single suffix-anchored canonical marker `[stream:<refDigest12>#<stream>]` at title end (C4).
    # Using sha256(targetRef)[:12] guarantees marker parsing is immune to `#`, `]`, or non-ASCII chars in valid Git branch names.
    my $norm_ref_dig12 = length($norm_ref) ? substr(sha256_hex(Encode::encode("UTF-8", $norm_ref)), 0, 12) : "";
    my $trailing_stream_slot = sub {
      my ($title) = @_;
      return () unless defined $title && $title =~ /\s*\[stream:([0-9a-f]{12})#([A-Za-z0-9][A-Za-z0-9._-]{0,63})\]\s*\z/;
      return ($1, lc($2));
    };
    my $has_trailing_stream_marker = sub {
      my ($title) = @_;
      return (defined $title && $title =~ /\s*\[stream:[^\]]+\]\s*\z/) ? 1 : 0;
    };
    # Unified slot semantics across board, bootstrap, and handoff (C3/C4):
    # - Omitted --stream selects ONLY the unnamed default slot (stream == "").
    # - Named --stream selects ONLY the exact (targetRef, lc(stream)) slot.
    # - Within any slot, a bound active group on disk is authoritative; otherwise match unbound pending windows.
    if (length($norm_ref)) {
      my $want_st_lc = lc($stream);
      my @bound = grep { lc($_->{stream} // "") eq $want_st_lc } @{$groups_by_ref{$norm_ref} || []};
      for my $g (@bound) {
        $push_group_lead->($g);
      }
      if (!@matches) {
        if (length($stream)) {
          for my $t (@active_coords) {
            next if exists $lead_group{$t->{threadId} // ""};
            my ($mdig12, $mst_lc) = $trailing_stream_slot->($t->{title} // "");
            next unless defined($mdig12) && $mdig12 eq $norm_ref_dig12 && $mst_lc eq $want_st_lc;
            push @matches, $t;
          }
        } else {
          my $tb_lc = lc($tb);
          (my $tail = $tb_lc) =~ s{\A.*/}{};
          # Only use suffix token when it is specific enough (e.g. version like 1.6.0 or >= 4 chars and not generic main/master/dev)
          my %generic = map { $_ => 1 } qw(main master dev develop staging prod release beta alpha feat fix perf chore);
          my $use_tail = (length($tail) >= 4 && !$generic{$tail}) ? 1 : 0;

          for my $t (@active_coords) {
            # C6/C3: never route a default-slot target branch to a lead bound to another active group OR a pending named-stream window.
            next if exists $lead_group{$t->{threadId} // ""};
            next if $has_trailing_stream_marker->($t->{title} // "");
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
    my $show = (length($tb) || length($stream)) ? \@matches : \@active_coords;
    for my $t (@$show) {
      my $title = $t->{title} // ""; $title =~ s/[\r\n\t]+/ /g;
      $out->(sprintf("CANDIDATE|%s|%s|%s|%s",
        $t->{threadId} // "",
        $t->{status} // "",
        $title,
        $t->{link} // "",
      ));
    }
  ' -- "$_json_file" "$_target_branch" "$_grp_json" "$_common" "$_target_stream" || {
    rm -f "$_grp_json"
    die "failed to parse t3 thread list or group projection output"
  }
  rm -f "$_grp_json"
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
  _target_stream="${12:-}"

  {
    if [ "$_mode" = "start" ]; then
      printf '$t3-branch-coordinator\n\n'
    fi
    printf '<!-- T3_HANDOFF_V1 -->\n'
    printf '## External Design / Plan Handoff\n'
    printf -- '- **HANDOFF_SOURCE**: `%s`\n' "$_source"
    printf -- '- **TARGET_PROJECT**: `%s`\n' "$_project"
    printf -- '- **TARGET_BRANCH**: `%s`\n' "${_target_branch:-TBD}"
    if [ -n "$_target_stream" ]; then
      printf -- '- **TARGET_STREAM**: `%s`\n' "$_target_stream"
    fi
    printf -- '- **UI_SIGN_OFF**: `%s`\n' "$_ui_sign_off"
    if [ -n "$_handoff_dir" ]; then
      printf -- '- **HANDOFF_DIR**: `%s`\n' "$_handoff_dir"
    fi
    printf '\n'

    if [ -s "$_artifacts_file" ]; then
      printf '### Finalized Artifacts (Absolute Paths)\n'
      while IFS= read -r _ap; do
        [ -n "$_ap" ] || continue
        printf -- '- `%s`\n' "$_ap"
      done < "$_artifacts_file"
      printf '\n'
    fi

    if [ -s "$_summary_file" ]; then
      printf '### Finalized Requirement & Design Summary\n'
      cat "$_summary_file"
      printf '\n\n'
    fi

    if [ -n "$_decisions" ]; then
      printf '### Confirmed Product / Interaction Decisions\n%s\n\n' "$_decisions"
    fi

    if [ -n "$_non_goals" ]; then
      printf '### Explicit Non-Goals\n%s\n\n' "$_non_goals"
    fi

    printf '### Coordinator Intake Instructions\n'
    if [ "$_ui_sign_off" = "completed" ]; then
      printf -- '- **External UI sign-off completed (`UI_SIGN_OFF=completed`)**: read and verify the finalized artifact paths above, **skip Step 2a dual-model UI mockups**, and proceed to Step 2 risk routing and Step 3 task-card dispatch (forwarding the verified artifact paths verbatim into the task card).\n'
    elif [ "$_ui_sign_off" = "pending" ]; then
      printf -- '- **UI sign-off pending (`UI_SIGN_OFF=pending`)**: use the drafts above to complete Step 2a UI sign-off before dispatching task cards.\n'
    else
      printf -- '- No external UI sign-off bypass applies; inspect and proceed per the standard `$t3-branch-coordinator` workflow.\n'
    fi
    if [ "$_mode" = "start" ]; then
      if [ -n "$_target_stream" ]; then
        printf -- '- Follow `$t3-branch-coordinator` Step 0 to bind/confirm target branch `%s` with stream `--stream %s` (optional `--pr-prefix "[%s]"`), inspect the codebase, confirm concisely with the user, and dispatch task cards.\n' "${_target_branch:-<TARGET_BRANCH>}" "$_target_stream" "$_target_stream"
      else
        printf -- '- Follow `$t3-branch-coordinator` Step 0 to bind/confirm target branch `%s`, inspect the codebase, confirm concisely with the user, and dispatch task cards.\n' "${_target_branch:-<TARGET_BRANCH>}"
      fi
    else
      printf -- '- Delivered to the active coordinator thread; assess against existing branch binding and ledger and schedule task cards accordingly.\n'
    fi
    printf -- '- Keep all downstream agent-to-agent payloads (task briefs, group commands, plans, reviews, receipts) in English; communicate with the user in the user'\''s language.\n'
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
