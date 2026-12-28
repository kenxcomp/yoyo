#!/usr/bin/env bash
# test-t3-handoff.sh — comprehensive unit & safety regression suite for
# plugins/t3-workflow/scripts/t3-handoff.sh.
#
# Usage: bash plugins/t3-workflow/scripts/test-t3-handoff.sh   (exit 0 = all pass)
# Compatible with macOS bash 3.2 (set -u).

set -u
HERE=$(cd "$(dirname "$0")" && pwd -P)
HANDOFF="$HERE/t3-handoff.sh"

TMP=$(mktemp -d "${TMPDIR:-/tmp}/t3-handoff-test.XXXXXX") || exit 2
trap 'rm -rf "$TMP"' EXIT

export HOME="$TMP/home"
mkdir -p "$HOME"
unset T3_MODEL_THREAD T3_MODEL_TASK
mkdir -p "$HOME/.config/t3-workflow" || exit 2

PASS=0; FAIL=0
ok()     { PASS=$((PASS + 1)); }
bad()    { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$*"; }
expect() { if [ "$2" = "$3" ]; then ok; else bad "$1: expected '$2', got '$3'"; fi; }
# Bash 3.2 %q may mix byte escapes and UTF-8 in dry-run COMMAND. Read keys as bytes.
kv()     { LC_ALL=C sed -n "s/^$1=//p" | head -n 1; }

# Isolated fake git repo + scratch artifacts + mock t3 binary
REPO="$TMP/business-repo"
mkdir -p "$REPO"
(
  cd "$REPO" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name T
  printf 'app\n' > app.swift && git add app.swift && git commit -qm base
) || exit 2

ART_SRC="$TMP/claude-out"
mkdir -p "$ART_SRC/sub"
printf '<!doctype html><h1>Final Mockup</h1>\n' > "$ART_SRC/design.html"
printf '<!doctype html><h1>Second Mockup</h1>\n' > "$ART_SRC/sub/design.html"
printf '# Spec\n- Keep single source of truth\n' > "$ART_SRC/spec.md"
printf 'Confirmed design summary with "quotes" & 中文内容\n' > "$ART_SRC/summary.md"

HANDOFF_ROOT="$TMP/t3-scratch/handoffs"
export T3_HANDOFF_ROOT="$HANDOFF_ROOT"

MOCK_LOG="$TMP/mock-t3.log"
MOCK_PAYLOAD="$TMP/mock-t3-stdin.txt"
MOCK_THREADS="$TMP/mock-threads.json"
MOCK_FAIL_LIST="$TMP/mock-fail-list"
MOCK_T3="$TMP/mock-t3"

cat > "$MOCK_T3" <<EOF
#!/usr/bin/env bash
set -u
printf 'CALL:%s\n' "\$*" >> "$MOCK_LOG"
case "\${1:-}" in
  status)
    [ -f "$MOCK_FAIL_LIST" ] && exit 1
    printf 'T3 Connect on\n'
    exit 0
    ;;
  app)
    printf 'APP_OPENED:%s\n' "\$*" >> "$MOCK_LOG"
    exit 0
    ;;
  thread)
    shift
    sub="\${1:-}"; shift || true
    case "\$sub" in
      list)
        if [ -f "$MOCK_FAIL_LIST" ]; then
          printf 'connection refused\n' >&2
          exit 1
        fi
        cat "$MOCK_THREADS"
        exit 0
        ;;
      start)
        # Ensure --wait is NEVER passed
        for a in "\$@"; do
          if [ "\$a" = "--wait" ]; then
            printf 'FORBIDDEN --wait\n' >&2
            exit 99
          fi
        done
        cat > "$MOCK_PAYLOAD"
        printf '{"threadId":"th-new-9001","link":"https://app.t3.codes/threads/env1/th-new-9001"}\n'
        exit 0
        ;;
      send)
        for a in "\$@"; do
          if [ "\$a" = "--wait" ]; then
            printf 'FORBIDDEN --wait\n' >&2
            exit 99
          fi
        done
        cat > "$MOCK_PAYLOAD"
        printf '{"threadId":"%s","link":"https://app.t3.codes/threads/env1/sent"}\n' "\${2:-th-sent}"
        exit 0
        ;;
    esac
    ;;
esac
printf 'unexpected mock args: %s\n' "\$*" >&2
exit 2
EOF
chmod +x "$MOCK_T3"
export T3_BIN="$MOCK_T3"

cat > "$MOCK_THREADS" <<'EOF'
[
  {"threadId":"coord-160","title":"创建 1.6.0 功能分支","link":"https://app.t3.codes/threads/env1/coord-160","status":"idle","settled":false,"relationshipToParent":null},
  {"threadId":"mcp:launch:task-160","title":"1.6.0 任务卡：想法页重构","link":"https://app.t3.codes/threads/env1/task-160","status":"running","settled":false,"relationshipToParent":null},
  {"threadId":"coord-152-old","title":"1.5.2 已关闭统筹","link":"https://app.t3.codes/threads/env1/coord-152-old","status":"completed","settled":true,"relationshipToParent":null},
  {"threadId":"coord-152-fork","title":"1.5.2 分支与想法页分块编辑","link":"https://app.t3.codes/threads/env1/coord-152-fork","status":"completed","settled":false,"relationshipToParent":"fork"},
  {"threadId":"coord-amb-1","title":"release/2.0 主分支统筹 A","link":"https://app.t3.codes/threads/env1/coord-amb-1","status":"idle","settled":false,"relationshipToParent":null},
  {"threadId":"coord-amb-2","title":"release/2.0 主分支统筹 B","link":"https://app.t3.codes/threads/env1/coord-amb-2","status":"running","settled":false,"relationshipToParent":null}
]
EOF

# ==============================================================================
# 1. Probe & list-coordinators filtering (ignores settled & mcp:launch:*)
# ==============================================================================
p_ok=$(bash "$HANDOFF" probe --project "$REPO" --target-branch "release/1.6.0")
expect "probe succeeds and matches single 1.6.0 coordinator (ignoring mcp:launch:*)" \
  "0:1:1:coord-160" \
  "$?:$(printf '%s\n' "$p_ok" | kv REACHABLE):$(printf '%s\n' "$p_ok" | kv MATCH_COUNT):$(printf '%s\n' "$p_ok" | kv MATCH_THREAD_ID)"

lc_152=$(bash "$HANDOFF" list-coordinators --project "$REPO" --target-branch "release/1.5.2")
expect "list-coordinators matches forked active coordinator and ignores settled thread" \
  "0:1:coord-152-fork" \
  "$?:$(printf '%s\n' "$lc_152" | kv MATCH_COUNT):$(printf '%s\n' "$lc_152" | kv MATCH_THREAD_ID)"

# Server unreachable fails closed with exit 2
touch "$MOCK_FAIL_LIST"
bash "$HANDOFF" probe --project "$REPO" >/dev/null 2>&1
expect "probe fails closed when T3 server is unreachable" "2" "$?"
rm -f "$MOCK_FAIL_LIST"

# ==============================================================================
# 2. Package outside git repo + duplicate filename dedupe + refuse inside git repo
# ==============================================================================
bash "$HANDOFF" package --slug "bad" --out-root "$REPO/scratch" --copy-file "$ART_SRC/design.html" >/dev/null 2>&1
expect "package refuses writing handoff bundle inside a Git working tree" "2" "$?"

pkg_out=$(bash "$HANDOFF" package --slug "idea-editor v2!" --copy-file "$ART_SRC/design.html" --copy-file "$ART_SRC/sub/design.html" --copy-file "$ART_SRC/spec.md" --summary-file "$ART_SRC/summary.md")
expect "package succeeds with 3 deduplicated artifacts" "0:3" "$?:$(printf '%s\n' "$pkg_out" | kv ARTIFACT_COUNT)"
PKG_DIR=$(printf '%s\n' "$pkg_out" | kv HANDOFF_DIR)
PKG_MAN=$(printf '%s\n' "$pkg_out" | kv MANIFEST_FILE)
[ -d "$PKG_DIR" ] && [ -f "$PKG_MAN" ] && [ -f "$PKG_DIR/artifacts/design.html" ] && [ -f "$PKG_DIR/artifacts/design-2.html" ] && [ -f "$PKG_DIR/HANDOFF-BRIEF.md" ] && ok || bad "package files or manifest missing"
perl -MJSON::PP -e 'open my $fh,"<",$ARGV[0] or die; local $/; my $j=JSON::PP->new->utf8->decode(<$fh>); die unless @{$j->{artifacts}}==3;' -- "$PKG_MAN"
expect "MANIFEST.json is valid JSON with 3 artifacts" "0" "$?"

# ==============================================================================
# 3. Dispatch auto-routing: single matching coordinator -> t3 thread send (stdin -)
# ==============================================================================
: > "$MOCK_LOG"
: > "$MOCK_PAYLOAD"
d_send=$(bash "$HANDOFF" dispatch \
  --project "$REPO" \
  --target-branch "release/1.6.0" \
  --source "Claude Desktop (Code)" \
  --ui-sign-off completed \
  --slug "idea-ui" \
  --copy-artifact "$ART_SRC/design.html" \
  --copy-artifact "$ART_SRC/spec.md" \
  --summary-file "$ART_SRC/summary.md" \
  --decisions "卡片圆角 16pt，顶部保留单栏切换" \
  --non-goals "本期不改同步协议")
expect "dispatch auto-routes to existing 1.6.0 coordinator in send mode" \
  "0:send:0:coord-160:completed:2" \
  "$?:$(printf '%s\n' "$d_send" | kv MODE):$(printf '%s\n' "$d_send" | kv DRY_RUN):$(printf '%s\n' "$d_send" | kv THREAD_ID):$(printf '%s\n' "$d_send" | kv UI_SIGN_OFF):$(printf '%s\n' "$d_send" | kv ARTIFACTS_COUNT)"
grep -q 'CALL:thread send --json coord-160 -' "$MOCK_LOG" && ok || bad "expected exact stdin send call"
grep -q 'UI_SIGN_OFF.*completed' "$MOCK_PAYLOAD" && grep -q 'skip Step 2a dual-model UI mockups' "$MOCK_PAYLOAD" && grep -q '## External Design / Plan Handoff' "$MOCK_PAYLOAD" && grep -q 'design.html' "$MOCK_PAYLOAD" && grep -q '本期不改同步协议' "$MOCK_PAYLOAD" && ok || bad "send payload missing required handoff fields"
grep -q '^\$t3-branch-coordinator$' "$MOCK_PAYLOAD" && bad "send mode should not prepend duplicate \$t3-branch-coordinator trigger" || ok

# Business repo git status MUST remain 100% clean!
expect "business repo git status stays clean after dispatch --copy-artifact" "" "$(git -C "$REPO" status --porcelain=v1 --untracked-files=all)"

# ==============================================================================
# 4. Dispatch ambiguity fail-closed when >1 active coordinator matches branch
# ==============================================================================
bash "$HANDOFF" dispatch --project "$REPO" --target-branch "release/2.0" --summary "test" >/dev/null 2>&1
expect "dispatch fails closed on ambiguous active coordinators (>1 match)" "2" "$?"

# Explicit --thread-id resolves ambiguity cleanly
: > "$MOCK_LOG"
d_expl=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "release/2.0" --thread-id "coord-amb-2" --summary "explicit target")
expect "dispatch with explicit --thread-id routes to specified thread" "0:send:coord-amb-2" "$?:$(printf '%s\n' "$d_expl" | kv MODE):$(printf '%s\n' "$d_expl" | kv THREAD_ID)"

# ==============================================================================
# 5. Dispatch new branch / --new-thread -> t3 thread start + default model + --open-app
# ==============================================================================
: > "$MOCK_LOG"
: > "$MOCK_PAYLOAD"
d_start=$(bash "$HANDOFF" dispatch \
  --project "$REPO" \
  --target-branch "release/1.7.0" \
  --title "1.7.0 日历卡片改版" \
  --ui-sign-off completed \
  --artifact "$PKG_DIR/artifacts/design.html" \
  --summary "新建 1.7.0 主统筹线程" \
  --worktree "origin/main" \
  --branch "release/1.7.0" \
  --open-app)
expect "dispatch starts new top-level coordinator thread and opens app" \
  "0:start:0:th-new-9001:https://app.t3.codes/threads/env1/th-new-9001:1:1" \
  "$?:$(printf '%s\n' "$d_start" | kv MODE):$(printf '%s\n' "$d_start" | kv DRY_RUN):$(printf '%s\n' "$d_start" | kv THREAD_ID):$(printf '%s\n' "$d_start" | kv THREAD_LINK):$(printf '%s\n' "$d_start" | kv ARTIFACTS_COUNT):$(printf '%s\n' "$d_start" | kv APP_OPENED)"
grep -q -- '--provider antigravity --model gemini-4-neon --option thought_level=high --worktree origin/main --branch release/1.7.0 --json' "$MOCK_LOG" && ok || bad "start command missing expected provider/model/option/worktree flags"
grep -q 'APP_OPENED:' "$MOCK_LOG" && ok || bad "--open-app did not invoke t3 app"
head -n 1 "$MOCK_PAYLOAD" | grep -q '^\$t3-branch-coordinator$' && ok || bad "start payload must begin with \$t3-branch-coordinator"

# Custom provider/model does not inject thought_level=high unless passed
: > "$MOCK_LOG"
d_custom=$(bash "$HANDOFF" dispatch --project "$REPO" --new-thread --provider claudeAgent --model claude-opus-5-5 --option effort=high --summary "custom model")
expect "dispatch supports custom provider/model/option" "0:start" "$?:$(printf '%s\n' "$d_custom" | kv MODE)"
grep -q -- '--provider claudeAgent --model claude-opus-5-5 --option effort=high' "$MOCK_LOG" && ok || bad "custom provider/model options not forwarded"
grep -q 'thought_level=high' "$MOCK_LOG" && bad "default thought_level leaked into custom provider call" || ok

# ==============================================================================
# 6. Dry-run preview (zero writes to t3 thread start/send)
# ==============================================================================
: > "$MOCK_LOG"
d_dry=$(bash "$HANDOFF" dispatch --project "$REPO" --new-thread --ui-sign-off completed --artifact "$ART_SRC/design.html" --summary "dry run check" --dry-run)
expect "dry-run exits 0 with DRY_RUN=1 and MODE=start" "0:1:start" "$?:$(printf '%s\n' "$d_dry" | kv DRY_RUN):$(printf '%s\n' "$d_dry" | kv MODE)"
printf '%s\n' "$d_dry" | grep -q 'PAYLOAD BEGIN' && printf '%s\n' "$d_dry" | grep -q 'UI_SIGN_OFF.*completed' && ok || bad "dry-run missing payload preview"
[ ! -s "$MOCK_LOG" ] && ok || bad "dry-run unexpectedly invoked mock t3 CLI!"

# ==============================================================================
# 7. Fail-closed validation checks
# ==============================================================================
bash "$HANDOFF" dispatch --project "$REPO" --wait --summary "x" >/dev/null 2>&1
expect "refuses --wait flag fail-closed" "2" "$?"
bash "$HANDOFF" dispatch --project "$REPO" --thread-id "t1" --new-thread --summary "x" >/dev/null 2>&1
expect "refuses combining --thread-id and --new-thread" "2" "$?"
bash "$HANDOFF" dispatch --project "$REPO" --ui-sign-off bogus --summary "x" >/dev/null 2>&1
expect "refuses invalid --ui-sign-off value" "2" "$?"
bash "$HANDOFF" dispatch --project "$REPO" --artifact "$TMP/does-not-exist.html" --summary "x" >/dev/null 2>&1
expect "refuses missing --artifact file" "2" "$?"
bash "$HANDOFF" dispatch --summary "missing project" >/dev/null 2>&1
expect "refuses missing --project" "2" "$?"
T3_BIN="$TMP/missing-t3" bash "$HANDOFF" probe >/dev/null 2>&1
expect "fails closed when T3_BIN is missing" "2" "$?"

# 8. The HANDOFF role is consulted only for implicit new-thread targets.
settings="$HOME/.config/t3-workflow/model-settings.json"
cat > "$settings" <<'EOF'
{
  "version": 1,
  "global": {"HANDOFF": {"provider":"codex","model":"gpt-6.3-astra","effort":"high","effortKey":"reasoningEffort"}},
  "projects": {}, "threads": {}, "tasks": {}, "presets": {}
}
EOF
: > "$MOCK_LOG"
bash "$HANDOFF" dispatch --project "$REPO" --new-thread --summary "use saved role" >/dev/null
expect "dispatch with saved HANDOFF succeeds" "0" "$?"
grep -q -- '--provider codex --model gpt-6.3-astra --option reasoningEffort=high --json' "$MOCK_LOG" &&
  ok || bad "saved HANDOFF provider, model and option must reach thread start"

preview_start() {
  bash "$HANDOFF" dispatch --project "$REPO" --new-thread --dry-run "$@" | kv COMMAND
}
custom=$(preview_start --option reasoningEffort=medium)
case "$custom" in
  *"--provider codex --model gpt-6.3-astra --option reasoningEffort=medium --json"*) ok ;;
  *) bad "explicit effort should replace saved value exactly once" ;;
esac
custom=$(preview_start --option serviceTier=priority)
case "$custom" in
  *"--option serviceTier=priority --option reasoningEffort=high --json"*) ok ;;
  *) bad "distinct options should preserve saved effort" ;;
esac

cat > "$settings" <<'EOF'
{
  "version": 1,
  "global": {"HANDOFF": {"provider":"example","model":"basic","effort":"","effortKey":""}},
  "projects": {}, "threads": {}, "tasks": {}, "presets": {}
}
EOF
custom=$(bash "$HANDOFF" dispatch --project "t3-project-opaque-id" --new-thread --dry-run | kv COMMAND)
case "$custom" in
  *"--provider example --model basic --json"*) ok ;;
  *) bad "global HANDOFF with a project id must not add unsupported effort options" ;;
esac

printf 'broken json\n' > "$settings"
: > "$MOCK_LOG"
bash "$HANDOFF" dispatch --project "$REPO" --new-thread >/dev/null 2>&1
expect "invalid model settings block implicit thread start" "2" "$?"
[ ! -s "$MOCK_LOG" ] && ok || bad "invalid settings must stop before dispatch"
custom=$(preview_start --provider claudeAgent --model claude-opus-5-5)
case "$custom" in
  *"--provider claudeAgent --model claude-opus-5-5 --json"*) ok ;;
  *) bad "explicit model bypasses saved settings" ;;
esac
bash "$HANDOFF" dispatch --project "$REPO" --thread-id coord-160 >/dev/null
expect "existing-thread send ignores even malformed model settings" "0" "$?"
grep -q 'CALL:thread send --json coord-160 -' "$MOCK_LOG" && ok || bad "send must keep its original model"

# ==============================================================================
# 9. Project Group projection (I-14 / D16): exclude renamed/retired Dispatchers &
#    workers across probe/list/dispatch/--thread-id, support project-ID-only fixtures,
#    and fail closed on corrupt group files.
# ==============================================================================
rm -f "$settings"
FLOW_PY="$HERE/t3-flow.py"
grp_boot=$(cd "$REPO" && python3 -B "$FLOW_PY" group bootstrap --target "release/3.0" --lead "lead-30" --project "proj-opaque-30" --lead-link "https://app.t3.codes/threads/env1/lead-30")
GID30=$(printf '%s' "$grp_boot" | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{groupId}')
(cd "$REPO" && python3 -B "$FLOW_PY" group bind-dispatcher --group "$GID30" --dispatcher "disp-old-30" >/dev/null)
(cd "$REPO" && python3 -B "$FLOW_PY" group bind-dispatcher --group "$GID30" --dispatcher "disp-active-30" --rotate --dead-evidence "dead" >/dev/null)
# Register >20 workers (C14 pagination test + C3 submitted/claimed task.settle command)
python3 - "$REPO" "$FLOW_PY" "$GID30" <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path
repo, flow_py, gid = sys.argv[1], sys.argv[2], sys.argv[3]
def run(*args):
    subprocess.run([sys.executable, "-B", flow_py, "group", *args], cwd=repo, check=True, stdout=subprocess.DEVNULL)
with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    # Register 22 local-direct-legacy workers (worker-01..worker-22) plus worker-30 via task.settle
    for idx in range(1, 23):
        tid = f"t-{idx:02d}"
        cid = f"c-ld-{idx:02d}"
        cf = td / f"{cid}.json"
        cf.write_text(json.dumps({
            "version": 1, "groupId": gid, "targetRef": "refs/heads/release/3.0",
            "commandId": cid, "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": tid, "transportMode": "local-direct-legacy",
        }))
        run("submit", "--file", str(cf))
        run("task-state", "--group", gid, "--task", tid, "--dispatcher", "disp-active-30", "--epoch", "2",
            "--environment", "local", "--remote-thread", f"worker-pg-{idx:02d}", "--worktree", f"/tmp/wt-pg-{idx:02d}")
    sf = td / "settle.json"
    sf.write_text(json.dumps({
        "version": 1, "groupId": gid, "targetRef": "refs/heads/release/3.0",
        "commandId": "c-cl-30", "op": "task.settle", "authSource": "user-confirmed",
        "evidenceRef": "u", "taskId": "t-30", "workerThreadId": "worker-30",
    }))
    sp = td / "settle-payload.json"
    sp.write_text(json.dumps({"worktreePath": "/tmp/wt30"}))
    run("submit", "--file", str(sf), "--payload", str(sp))
    run("claim", "--group", gid, "--dispatcher", "disp-active-30", "--epoch", "2", "--command", "c-cl-30")
    run("freeze-cleanup", "--group", gid, "--command", "c-cl-30", "--task", "t-30",
        "--worker-thread", "worker-30", "--worktree", "/tmp/wt30", "--dispatcher", "disp-active-30", "--epoch", "2")
PY

cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"lead-30","title":"自由讨论窗口 release/3.1","projectPath":"$REPO","link":"https://app.t3.codes/threads/env1/lead-30","status":"idle","settled":false,"relationshipToParent":null},
  {"threadId":"disp-active-30","title":"release/3.0 改名后的后台调度","projectPath":"$REPO","link":"https://app.t3.codes/threads/env1/disp-active-30","status":"idle","settled":false,"relationshipToParent":null},
  {"threadId":"disp-old-30","title":"release/3.0 退役调度器","projectPath":"$REPO","link":"https://app.t3.codes/threads/env1/disp-old-30","status":"idle","settled":false,"relationshipToParent":null},
  {"threadId":"worker-30","title":"release/3.0 任务执行器","projectPath":"$REPO","link":"https://app.t3.codes/threads/env1/worker-30","status":"running","settled":false,"relationshipToParent":null},
  {"threadId":"worker-pg-22","title":"release/3.0 分页外执行器","projectPath":"$REPO","link":"https://app.t3.codes/threads/env1/worker-pg-22","status":"running","settled":false,"relationshipToParent":null}
]
EOF

# Project-ID-only fixture resolves repo via thread metadata and routes strictly to lead-30!
lc_grp=$(bash "$HANDOFF" list-coordinators --project "proj-opaque-30" --target-branch "release/3.0")
expect "group projection routes strictly to lead-30 even when Dispatcher was renamed" "0:1:lead-30" \
  "$?:$(printf '%s\n' "$lc_grp" | kv MATCH_COUNT):$(printf '%s\n' "$lc_grp" | kv MATCH_THREAD_ID)"
expect "group projection excludes active/retired Dispatchers and >20 workers from active coordinators" "1" \
  "$(printf '%s\n' "$lc_grp" | kv ACTIVE_COORDINATORS_COUNT)"

# C6: Ungrouped target branch release/3.1 MUST NOT match lead-30 (already bound to release/3.0 group) even if title mentions release/3.1!
lc_other=$(bash "$HANDOFF" list-coordinators --project "$REPO" --target-branch "release/3.1")
expect "ungrouped branch never falls back to another active group's lead window by title" "0:0" \
  "$?:$(printf '%s\n' "$lc_other" | kv MATCH_COUNT)"

# Explicit --thread-id CANNOT bypass Dispatcher or worker (including #22 beyond pagination!) exclusion!
bash "$HANDOFF" dispatch --project "proj-opaque-30" --thread-id "disp-active-30" >/dev/null 2>&1
expect "--thread-id refuses active Dispatcher" "2" "$?"
bash "$HANDOFF" dispatch --project "proj-opaque-30" --thread-id "disp-old-30" >/dev/null 2>&1
expect "--thread-id refuses retired Dispatcher" "2" "$?"
bash "$HANDOFF" dispatch --project "proj-opaque-30" --thread-id "worker-30" >/dev/null 2>&1
expect "--thread-id refuses registered worker" "2" "$?"
bash "$HANDOFF" dispatch --project "proj-opaque-30" --thread-id "worker-pg-22" >/dev/null 2>&1
expect "--thread-id refuses worker #22 beyond default 20-task page size" "2" "$?"

# C6: Opaque --project ID with no local path in thread metadata fails closed (cannot bypass group exclusions!)
cat > "$MOCK_THREADS" <<'EOF'
[
  {"threadId":"disp-active-30","title":"opaque thread without path","status":"idle","settled":false,"relationshipToParent":null}
]
EOF
bash "$HANDOFF" dispatch --project "proj-opaque-nopath" --thread-id "disp-active-30" --dry-run >/dev/null 2>&1
expect "opaque --project without resolvable repo path fails closed on --thread-id" "2" "$?"
bash "$HANDOFF" list-coordinators --project "proj-opaque-nopath" --target-branch "release/3.0" >/dev/null 2>&1
expect "opaque --project without resolvable repo path fails closed on list-coordinators" "2" "$?"

# Corrupt group file MUST fail closed (no auto-dispatch or legacy title fallback!)
CORRUPT_G="$REPO/.git/t3-project-groups-v1/groups/deadbeef.json"
printf '{not-valid-json\n' > "$CORRUPT_G"
chmod 600 "$CORRUPT_G"
bash "$HANDOFF" probe --project "$REPO" --target-branch "release/3.0" >/dev/null 2>&1
expect "corrupt group file fails closed on probe" "2" "$?"
bash "$HANDOFF" dispatch --project "$REPO" --target-branch "release/3.0" --dry-run >/dev/null 2>&1
expect "corrupt group file fails closed on auto-dispatch" "2" "$?"
rm -f "$CORRUPT_G"

# Multi-stream routing on the SAME branch (main): v1.6.0 and v1.6.1 coexist without overwriting each other!
(cd "$REPO" && python3 -B "$HERE/t3-flow.py" group bootstrap --target main --stream v1.6.0 --pr-prefix "[v1.6.0]" --lead "lead-main-160" --project "proj-ms" --lead-link "[1.6.0 Main](t3://lead-main-160)" >/dev/null)
(cd "$REPO" && python3 -B "$HERE/t3-flow.py" group bootstrap --target main --stream v1.6.1 --pr-prefix "[v1.6.1]" --lead "lead-main-161" --project "proj-ms" --lead-link "[1.6.1 Main](t3://lead-main-161)" >/dev/null)
cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"lead-main-160","title":"Main 协调器 v1.6.0","link":"[1.6.0 Main](t3://lead-main-160)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"lead-main-161","title":"Main 协调器 v1.6.1","link":"[1.6.1 Main](t3://lead-main-161)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"}
]
EOF

bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --dry-run > "$TMP/ms-no-default.out" 2>&1
expect "multi-stream main without default group and without --stream starts default slot (matching group board)" "0:start:" \
  "$?:$(kv MODE < "$TMP/ms-no-default.out"):$(kv TARGET_STREAM < "$TMP/ms-no-default.out")"

# Add default unnamed group on main alongside v1.6.0 & v1.6.1 -> omitted --stream routes cleanly to default lead!
(cd "$REPO" && python3 -B "$HERE/t3-flow.py" group bootstrap --target main --lead "lead-main-def" --project "proj-ms" --lead-link "[Main Default](t3://lead-main-def)" >/dev/null)
cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"lead-main-def","title":"Main 默认协调器","link":"[Main Default](t3://lead-main-def)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"lead-main-160","title":"Main 协调器 v1.6.0","link":"[1.6.0 Main](t3://lead-main-160)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"lead-main-161","title":"Main 协调器 v1.6.1","link":"[1.6.1 Main](t3://lead-main-161)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"}
]
EOF
ms_def=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --dry-run)
expect "main with default + named streams routes omitted --stream to default lead" "send:lead-main-def:" \
  "$(printf '%s\n' "$ms_def" | kv MODE):$(printf '%s\n' "$ms_def" | kv THREAD_ID):$(printf '%s\n' "$ms_def" | kv TARGET_STREAM)"

# Close default group so subsequent tests verify no-default-group behavior cleanly
(cd "$REPO" && python3 -B "$HERE/t3-flow.py" group close --group "$(cd "$REPO" && python3 -B "$HERE/t3-flow.py" group board --target main --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["group"]["groupId"])')" --lead "lead-main-def" >/dev/null)

ms_160=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.0" --dry-run)
expect "multi-stream main with --stream v1.6.0 routes to lead-main-160" "send:lead-main-160:v1.6.0" \
  "$(printf '%s\n' "$ms_160" | sed -n 's/^MODE=//p'):$(printf '%s\n' "$ms_160" | sed -n 's/^THREAD_ID=//p'):$(printf '%s\n' "$ms_160" | sed -n 's/^TARGET_STREAM=//p')"

ms_161=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.1" --dry-run)
expect "multi-stream main with --stream v1.6.1 routes to lead-main-161" "send:lead-main-161:v1.6.1" \
  "$(printf '%s\n' "$ms_161" | sed -n 's/^MODE=//p'):$(printf '%s\n' "$ms_161" | sed -n 's/^THREAD_ID=//p'):$(printf '%s\n' "$ms_161" | sed -n 's/^TARGET_STREAM=//p')"

ms_162=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.2" --dry-run)
expect "uncreated stream v1.6.2 on main starts a fresh thread with stream hint" "start:v1.6.2:1" \
  "$(printf '%s\n' "$ms_162" | sed -n 's/^MODE=//p'):$(printf '%s\n' "$ms_162" | sed -n 's/^TARGET_STREAM=//p'):$(printf '%s\n' "$ms_162" | grep -c -- '--stream v1.6.2')"

# C6: Live (non-dry-run) dispatch emits identical metadata keys (including TARGET_STREAM=) as --dry-run
ms_live=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.1" --summary "live stream check")
expect "live dispatch outputs TARGET_STREAM=v1.6.1 and routes to lead-main-161" "send:0:lead-main-161:v1.6.1" \
  "$(printf '%s\n' "$ms_live" | kv MODE):$(printf '%s\n' "$ms_live" | kv DRY_RUN):$(printf '%s\n' "$ms_live" | kv THREAD_ID):$(printf '%s\n' "$ms_live" | kv TARGET_STREAM)"
dry_keys=$(printf '%s\n' "$ms_161" | sed -n '/^COMMAND=/q; s/=.*//p' | tr '\n' ',')
live_keys=$(printf '%s\n' "$ms_live" | sed -n 's/=.*//p' | tr '\n' ',')
expect "dry-run and live dispatch emit identical metadata key sets" "$dry_keys" "$live_keys"

# C4/C3: Pending unbound thread uses suffix-anchored hex marker `[stream:<refDigest12>#<stream>]`
MAIN_M160=$(python3 -B "$HERE/t3-flow.py" group canonicalize --target main --stream v1.6.0 | python3 -c 'import json,sys; print(json.load(sys.stdin)["marker"])')
MAIN_M162=$(python3 -B "$HERE/t3-flow.py" group canonicalize --target main --stream v1.6.2 | python3 -c 'import json,sys; print(json.load(sys.stdin)["marker"])')
MAIN_M163=$(python3 -B "$HERE/t3-flow.py" group canonicalize --target main --stream v1.6.3 | python3 -c 'import json,sys; print(json.load(sys.stdin)["marker"])')
cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"lead-main-160","title":"Main 协调器 v1.6.0","link":"[1.6.0 Main](t3://lead-main-160)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"lead-main-161","title":"Main 协调器 v1.6.1","link":"[1.6.1 Main](t3://lead-main-161)","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"pending-main-160-prose","title":"main v1.6.0 (backport from $MAIN_M162) $MAIN_M160","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"pending-main-162","title":"[Handoff] main $MAIN_M162","link":"[Pending 1.6.2](t3://pending-162)","status":"running","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"}
]
EOF
ms_def_pending=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --dry-run)
expect "omitted --stream does not hijack pending named-stream window on main" "start:" \
  "$(printf '%s\n' "$ms_def_pending" | kv MODE):$(printf '%s\n' "$ms_def_pending" | kv TARGET_STREAM)"
ms_162_dup=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.2" --dry-run)
expect "repeated handoff for unbound stream v1.6.2 matches trailing marker only (ignoring mid-title prose)" "send:pending-main-162:v1.6.2" \
  "$(printf '%s\n' "$ms_162_dup" | kv MODE):$(printf '%s\n' "$ms_162_dup" | kv THREAD_ID):$(printf '%s\n' "$ms_162_dup" | kv TARGET_STREAM)"
ms_162_fullref=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "refs/heads/main" --stream "v1.6.2" --dry-run)
expect "retrying with refs/heads/main still matches the same unbound pending window" "send:pending-main-162:v1.6.2" \
  "$(printf '%s\n' "$ms_162_fullref" | kv MODE):$(printf '%s\n' "$ms_162_fullref" | kv THREAD_ID):$(printf '%s\n' "$ms_162_fullref" | kv TARGET_STREAM)"
ms_163=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.3" --title "Copied $MAIN_M160" --dry-run)
M163_HEX=$(printf '%s' "$MAIN_M163" | sed 's/^\[stream://; s/#.*//')
expect "copied sibling marker in --title is stripped and replaced by single trailing target marker" "start:v1.6.3:1:0" \
  "$(printf '%s\n' "$ms_163" | kv MODE):$(printf '%s\n' "$ms_163" | kv TARGET_STREAM):$(printf '%s\n' "$ms_163" | grep -c "stream:${M163_HEX}\\\\*#v1\\.6\\.3"):$(printf '%s\n' "$ms_163" | grep -c "stream:${M163_HEX}\\\\*#v1\\.6\\.0")"

# Default-slot start with copied named marker strips the marker so it never steals named-stream handoffs
ms_def_copied=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --title "Copied $MAIN_M162" --dry-run)
expect "default-slot start strips copied trailing stream marker from --title" "start:0" \
  "$(printf '%s\n' "$ms_def_copied" | kv MODE):$(printf '%s\n' "$ms_def_copied" | grep -c "stream:${M163_HEX}")"

# Branches with `#` and `]` generate parse-safe hex markers that round-trip cleanly on retry!
for special_br in "release/1.6#rc" "release/1.6]rc"; do
  SP_MK=$(python3 -B "$HERE/t3-flow.py" group canonicalize --target "$special_br" --stream "v1.6.1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["marker"])')
  cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"pending-special","title":"[Handoff] $special_br $SP_MK","status":"running","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"}
]
EOF
  sp_res=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "$special_br" --stream "v1.6.1" --dry-run)
  expect "special-char branch ($special_br) marker round-trips cleanly via MODE=send" "send:pending-special:v1.6.1" \
    "$(printf '%s\n' "$sp_res" | kv MODE):$(printf '%s\n' "$sp_res" | kv THREAD_ID):$(printf '%s\n' "$sp_res" | kv TARGET_STREAM)"
done

# --stream without --target-branch fails closed (no stream-only marker drift!)
bash "$HANDOFF" dispatch --project "$REPO" --stream "v1.6.3" --dry-run >/dev/null 2>&1
expect "--stream without --target-branch fails closed" "2" "$?"

# Ambiguous pending unbound windows with same canonical marker fail closed
cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"pending-162-a","title":"[Handoff] main $MAIN_M162","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"},
  {"threadId":"pending-162-b","title":"Custom $MAIN_M162","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"}
]
EOF
bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6.2" --dry-run >/dev/null 2>&1
expect "multiple pending unbound windows with same canonical marker fail closed" "2" "$?"

# C7: Canonicalization delegates to group_store (whitespace-only target rejected, teams/refs/main stays short branch)
bash "$HANDOFF" dispatch --project "$REPO" --target-branch "   " --dry-run >/dev/null 2>&1
expect "whitespace-only --target-branch fails closed before start" "2" "$?"
cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"pending-teams-refs","title":"[Handoff] teams/refs/main","status":"idle","settled":false,"relationshipToParent":null,"worktreePath":"$REPO"}
]
EOF
ms_teams=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "teams/refs/main" --dry-run)
expect "short branch containing refs/ mid-name preserves short display and matches pending window" "send:pending-teams-refs:teams/refs/main" \
  "$(printf '%s\n' "$ms_teams" | kv MODE):$(printf '%s\n' "$ms_teams" | kv THREAD_ID):$(printf '%s\n' "$ms_teams" | kv TARGET_BRANCH)"
err_slash=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "v1.6/RC" --dry-run 2>&1)
expect "invalid --stream with slash rejected with original value in error" "2:1" \
  "$?:$(printf '%s' "$err_slash" | grep -c "v1.6/RC")"
bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "../bad" --new-thread --dry-run >/dev/null 2>&1
expect "invalid --stream with .. rejected on --new-thread" "2" "$?"
bash "$HANDOFF" dispatch --project "$REPO" --target-branch "refs/tags/v1.6.1" --stream "v1.6.1" --dry-run >/dev/null 2>&1
expect "invalid --target-branch refs/tags/... rejected before thread start" "2" "$?"
ms_padded=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch " main " --stream "v1.6.1" --dry-run)
expect "whitespace-padded --target-branch matches bound main/v1.6.1 via canonicalize" "send:lead-main-161:main:v1.6.1" \
  "$(printf '%s\n' "$ms_padded" | kv MODE):$(printf '%s\n' "$ms_padded" | kv THREAD_ID):$(printf '%s\n' "$ms_padded" | kv TARGET_BRANCH):$(printf '%s\n' "$ms_padded" | kv TARGET_STREAM)"
ms_ws=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "release/3.0" --stream "   " --dry-run)
expect "whitespace-only --stream normalizes to empty default stream (matching normalize_stream)" "0:" \
  "$?:$(printf '%s\n' "$ms_ws" | kv TARGET_STREAM)"
NBSP_STREAM=$(printf '\302\240v1.6.1\302\240')
ms_nbsp=$(bash "$HANDOFF" dispatch --project "$REPO" --target-branch "main" --stream "$NBSP_STREAM" --dry-run)
expect "Unicode-whitespace-trimmed --stream resolves cleanly to v1.6.1" "send:lead-main-161:v1.6.1" \
  "$(printf '%s\n' "$ms_nbsp" | kv MODE):$(printf '%s\n' "$ms_nbsp" | kv THREAD_ID):$(printf '%s\n' "$ms_nbsp" | kv TARGET_STREAM)"

# #24: Repo path containing spaces excludes bound grouped workers in t3-flow-v1/*.json
REPO_SP="$TMP/handoff repo with spaces"
mkdir -p "$REPO_SP"
git -C "$REPO_SP" init -q -b main
git -C "$REPO_SP" config user.email test@example.invalid
git -C "$REPO_SP" config user.name Test
printf 'ok\n' > "$REPO_SP/f.txt"
git -C "$REPO_SP" add f.txt
git -C "$REPO_SP" commit -qm init
SP_COMMON=$(git -C "$REPO_SP" rev-parse --path-format=absolute --git-common-dir)
mkdir -p "$SP_COMMON/t3-flow-v1"
cat > "$SP_COMMON/t3-flow-v1/task-space-worker.json" <<'EOF'
{"version":2,"thread":"worker-space-1"}
EOF
cat > "$MOCK_THREADS" <<EOF
[
  {"threadId":"worker-space-1","title":"[Handoff] main","status":"running","settled":false,"relationshipToParent":null,"worktreePath":"$REPO_SP"}
]
EOF
sp_auto=$(bash "$HANDOFF" dispatch --project "$REPO_SP" --target-branch "main" --dry-run)
expect "#24: space-containing repo path excludes t3-flow-v1 grouped worker from auto-routing" "0:start" \
  "$?:$(printf '%s\n' "$sp_auto" | kv MODE)"
sp_direct_err=$(bash "$HANDOFF" dispatch --project "$REPO_SP" --thread-id "worker-space-1" --dry-run 2>&1)
expect "#24: space-containing repo path refuses explicit --thread-id targeting t3-flow-v1 grouped worker" "2:1" \
  "$?:$(printf '%s' "$sp_direct_err" | grep -c "bound grouped worker")"

printf '%s passed, %s failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
