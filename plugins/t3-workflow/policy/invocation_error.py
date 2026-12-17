"""AC-8 invocation-error evidence capture, legacy proof checks, and unified failure-obligation resolution (I-26)."""
import hashlib
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time

TIER_ORDER = ("non-test", "focused", "task-full", "repo-wide")
TIER_RANK = {name: idx for idx, name in enumerate(TIER_ORDER)}
SPAWN_FAILURE_KINDS = ("exec-not-found", "exec-permission", "exec-os-error")
CODE_DEFECT_CAUSES = frozenset({"focused-scope-gap", "cross-module-regression", "red-spec-mismatch"})

MAX_CHAIN_DEPTH = 8
MAX_CAPTURE_CHUNK = 2048
MAX_PRE_EXEC_DURATION_MS = 10_000

_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[A-Za-z0-9._\-+/=]+"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)['\"]?[A-Za-z0-9._\-+/=]{8,}['\"]?"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|sk|xoxb|xoxp)_[A-Za-z0-9_\-]{12,}\b"),
)

_TEST_STARTED_PATTERNS = (
    re.compile(r"\bcollected\s+\d+\s+items?\b", re.IGNORECASE),
    re.compile(r"\bTest Suite\s+['\"]", re.IGNORECASE),
    re.compile(r"\bRunning\s+\d+\s+tests?\b", re.IGNORECASE),
    re.compile(r"\bRan\s+\d+\s+tests?\s+in\b", re.IGNORECASE),
    re.compile(r"\btest result:\s*(?:ok|FAILED)\b", re.IGNORECASE),
    re.compile(r"^===\s+RUN\s+", re.MULTILINE),
    re.compile(r"^(?:ok|not ok)\s+\d+\b", re.MULTILINE),
    re.compile(r"^\s*(?:PASS|FAIL)\s+\S+", re.MULTILINE),
    re.compile(r"\bTests:\s+\d+\s+(?:passed|failed|total)\b", re.IGNORECASE),
)

_COMPILE_OR_RUNTIME_ERROR_PATTERNS = (
    re.compile(r"\b(?:swiftc|swift-frontend|swift-driver|clang|clang\+\+|gcc|g\+\+|cc|ld|ld64|lld|rustc|javac|tsc)\b[^\n]*:\s*error:", re.IGNORECASE),
    re.compile(r"\bBuilding for (?:debugging|release)\.\.\.", re.IGNORECASE),
    re.compile(r"\bPlanning build\b", re.IGNORECASE),
    re.compile(r"^\[\d+/\d+\]\s+(?:Compiling|Linking|Emitting|Merging|Planning|Building|Applying)\b", re.MULTILINE),
    re.compile(r"^\s*(?:Compiling|Linking)\s+\S+", re.MULTILINE),
    re.compile(r"\berror:\s*fatalError\b", re.IGNORECASE),
    re.compile(r"\b(?:Command CompileSwift|Command SwiftCompile|CompileSwiftSources)\b"),
    re.compile(r"\berror\[E\d+\]:"),
    re.compile(r"\bfailed to run custom build command\b", re.IGNORECASE),
    re.compile(r"\berror:\s*could not compile\b", re.IGNORECASE),
    re.compile(r"\bprocess didn't exit successfully\b", re.IGNORECASE),
    re.compile(r"^\s*---\s+(?:stdout|stderr)\s*$", re.MULTILINE),
    re.compile(r"\bcargo:rerun-if-", re.IGNORECASE),
    re.compile(r"Traceback \(most recent call last\):"),
    re.compile(r"\b(?:AssertionError|SyntaxError|NameError|TypeError|ValueError|ImportError|ModuleNotFoundError|AttributeError|RuntimeError)\b:"),
    re.compile(r"\berror:\s*compile\b|\bBUILD FAILED\b|\berror TS\d+:", re.IGNORECASE),
)

_USAGE_REJECT_PATTERNS = (
    # Python argparse / pytest / unittest
    re.compile(r"\bunrecognized arguments?\b", re.IGNORECASE),
    re.compile(r"\boption\s+\S+\s+not recognized\b", re.IGNORECASE),
    re.compile(r"\bno such option\b", re.IGNORECASE),
    # Go test / flag package
    re.compile(r"\bflag provided but not defined\b", re.IGNORECASE),
    re.compile(r"^\s*go(?:\s+\S+)?:\s+(?:unknown flag|unknown subcommand)\b", re.MULTILINE | re.IGNORECASE),
    # Cargo / clap top-level CLI errors
    re.compile(r"\berror:\s+unexpected argument\s+'[^']+'", re.IGNORECASE),
    re.compile(r"\berror:\s+no such command:\s+", re.IGNORECASE),
    # Swift ArgumentParser (capital "Error: Unknown option / Unexpected argument / Missing expected argument")
    re.compile(r"^\s*Error:\s+(?:Unknown option|Unexpected argument|Missing expected argument|Missing value for)\b", re.MULTILINE),
    # xcodebuild / jest / vitest / npm / pnpm / yarn / bun / make / ctest / shell runners
    re.compile(
        r"^\s*(?:pytest|python3?(?:\.\d+)?|cargo|go|npm|pnpm|yarn|bun|jest|vitest|xcodebuild|swift|ctest|make|bash|sh|zsh|t3-\S+)\b[^\n]*:\s*"
        r"(?:error:\s*)?(?:unknown|invalid|illegal|unrecognized|missing|unexpected)\s+(?:option|flag|argument|command|subcommand|choice|operand|value)\b",
        re.MULTILINE | re.IGNORECASE,
    ),
    re.compile(r"\bUnrecognized CLI Options\b"),
    re.compile(r"\boption requires an argument\b", re.IGNORECASE),
    re.compile(r"\billegal option\s+--?\S+", re.IGNORECASE),
    # Runner-scoped usage banner (strictly known CLI test runners)
    re.compile(
        r"^(?:usage|Usage):\s+(?:python3?|pytest|cargo|go|npm|pnpm|yarn|bun|xcodebuild|swift|jest|vitest|ctest|make|bash|sh|t3-\S+)\b",
        re.MULTILINE,
    ),
)


def _redact_bounded_text(text):
    raw = text or ""
    for pat in _SECRET_PATTERNS:
        raw = pat.sub(lambda m: (m.group(1) + "[REDACTED]") if m.lastindex else "[REDACTED]", raw)
    return raw


def max_tier_enum(*tiers):
    best = "non-test"
    best_rank = 0
    for t in tiers:
        if t in TIER_RANK and TIER_RANK[t] > best_rank:
            best = t
            best_rank = TIER_RANK[t]
    return best


def redact_and_bound(text, *, chunk_bytes=MAX_CAPTURE_CHUNK):
    data = (text or "").encode("utf-8", errors="replace")
    if len(data) <= chunk_bytes * 2:
        return _redact_bounded_text(data.decode("utf-8", errors="replace"))
    head = data[:chunk_bytes].decode("utf-8", errors="ignore")
    tail = data[-chunk_bytes:].decode("utf-8", errors="ignore")
    return _redact_bounded_text(head) + "\n...[truncated]...\n" + _redact_bounded_text(tail)


def analyze_pre_exec_evidence(stdout_text, stderr_text, *, exit_code, duration_ms, spawn_failure_kind=None):
    """Positive pre-execution invocation-error proof over dual-stream output (I-26, C11)."""
    combined = (stdout_text or "") + ("\n" if stdout_text and stderr_text else "") + (stderr_text or "")
    bounded = redact_and_bound(combined)
    digest = hashlib.sha256(bounded.encode("utf-8")).hexdigest()

    if spawn_failure_kind == "exec-not-found":
        return {"preExecUsageRejected": True, "outputEvidenceDigest": digest, "spawnFailureKind": spawn_failure_kind}
    if spawn_failure_kind in ("exec-permission", "exec-os-error"):
        return {"preExecUsageRejected": False, "outputEvidenceDigest": digest, "spawnFailureKind": spawn_failure_kind}
    if exit_code == 0:
        return {"preExecUsageRejected": False, "outputEvidenceDigest": digest, "spawnFailureKind": None}

    started = any(p.search(combined) for p in _TEST_STARTED_PATTERNS)
    compile_or_runtime = any(p.search(combined) for p in _COMPILE_OR_RUNTIME_ERROR_PATTERNS)
    rejected = any(p.search(combined) for p in _USAGE_REJECT_PATTERNS)
    ok = bool(
        isinstance(duration_ms, int)
        and 0 <= duration_ms < MAX_PRE_EXEC_DURATION_MS
        and not started
        and not compile_or_runtime
        and rejected
    )
    return {"preExecUsageRejected": ok, "outputEvidenceDigest": digest, "spawnFailureKind": None}


class _StreamCollector:
    """O(1)-memory bounded head/tail capture and streaming line matcher for run_managed_with_tee (C20)."""

    MAX_LINE_BYTES = 8192

    def __init__(self, chunk_bytes=MAX_CAPTURE_CHUNK):
        self.chunk_bytes = chunk_bytes
        self.head = bytearray()
        self.tail = bytearray()
        self.total_bytes = 0
        self._line_buf = bytearray()
        self.saw_test_started = False
        self.saw_usage_reject = False
        self.saw_compile_or_runtime = False

    def _scan_line(self, raw_line):
        if not raw_line:
            return
        line = raw_line.decode("utf-8", errors="replace")
        if not self.saw_test_started and any(p.search(line) for p in _TEST_STARTED_PATTERNS):
            self.saw_test_started = True
        if not self.saw_compile_or_runtime and any(p.search(line) for p in _COMPILE_OR_RUNTIME_ERROR_PATTERNS):
            self.saw_compile_or_runtime = True
        if not self.saw_usage_reject and any(p.search(line) for p in _USAGE_REJECT_PATTERNS):
            self.saw_usage_reject = True

    def feed(self, chunk):
        if not chunk:
            return
        self.total_bytes += len(chunk)
        rem_head = self.chunk_bytes - len(self.head)
        if rem_head > 0:
            self.head.extend(chunk[:rem_head])
        if len(chunk) >= self.chunk_bytes:
            self.tail = bytearray(chunk[-self.chunk_bytes:])
        else:
            self.tail.extend(chunk)
            if len(self.tail) > self.chunk_bytes:
                del self.tail[:-self.chunk_bytes]
        # Incremental line-level scanning with bounded partial line buffer
        self._line_buf.extend(chunk)
        while True:
            nl = self._line_buf.find(b"\n")
            if nl == -1:
                if len(self._line_buf) > self.MAX_LINE_BYTES:
                    self._scan_line(bytes(self._line_buf[:self.MAX_LINE_BYTES]))
                    del self._line_buf[:self.MAX_LINE_BYTES]
                break
            line_bytes = bytes(self._line_buf[:nl])
            del self._line_buf[:nl + 1]
            self._scan_line(line_bytes)

    def finish(self):
        if self._line_buf:
            self._scan_line(bytes(self._line_buf))
            self._line_buf.clear()

    def bounded_text(self):
        if self.total_bytes <= self.chunk_bytes:
            return _redact_bounded_text(self.head.decode("utf-8", errors="replace"))
        if self.total_bytes <= self.chunk_bytes * 2:
            overlap = self.chunk_bytes * 2 - self.total_bytes
            non_overlap_tail = bytes(self.tail[overlap:])
            full = bytes(self.head) + non_overlap_tail
            return _redact_bounded_text(full.decode("utf-8", errors="replace"))
        h = self.head.decode("utf-8", errors="ignore")
        t = self.tail.decode("utf-8", errors="ignore")
        return _redact_bounded_text(h) + "\n...[truncated]...\n" + _redact_bounded_text(t)


def verify_legacy_evidence_file(evidence_path, *, exit_code, duration_ms):
    """Verify explicit pre-execution proof file for --reclassify-legacy (I-26)."""
    p = Path(evidence_path)
    if not p.exists() or p.is_symlink() or not p.is_file():
        raise ValueError("LEGACY_EVIDENCE_INVALID: --evidence-file must be an existing regular non-symlink file")
    raw_bytes = p.read_bytes()
    if not raw_bytes.strip():
        raise ValueError("LEGACY_EVIDENCE_INVALID: --evidence-file is empty")
    text = raw_bytes.decode("utf-8", errors="replace")
    ev = analyze_pre_exec_evidence(text, "", exit_code=exit_code, duration_ms=duration_ms, spawn_failure_kind=None)
    if not ev["preExecUsageRejected"]:
        raise ValueError(
            "INVOCATION_ERROR_EVIDENCE_REJECTED: legacy evidence file does not prove pre-execution argument rejection"
        )
    return hashlib.sha256(raw_bytes).hexdigest()


def run_managed_with_tee(exec_argv, *, cwd, env, on_started=None, start_new_session=True):
    """Run managed command with shell=False, live terminal streaming, and O(1)-memory dual-stream analysis (C20)."""
    started = time.monotonic()
    out_collector = _StreamCollector()
    err_collector = _StreamCollector()
    spawn_kind = None
    exec_rc = 127

    try:
        proc = subprocess.Popen(
            exec_argv,
            cwd=cwd,
            env=env,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=start_new_session,
        )
    except FileNotFoundError as exc:
        sys.stderr.write(f"t3-test-gate: failed to execute command: {exc}\n")
        spawn_kind = "exec-not-found"
        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        ev = analyze_pre_exec_evidence("", str(exc), exit_code=127, duration_ms=duration_ms, spawn_failure_kind=spawn_kind)
        return {"exitCode": 127, "durationMs": duration_ms, **ev}
    except PermissionError as exc:
        sys.stderr.write(f"t3-test-gate: failed to execute command: {exc}\n")
        spawn_kind = "exec-permission"
        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        ev = analyze_pre_exec_evidence("", str(exc), exit_code=126, duration_ms=duration_ms, spawn_failure_kind=spawn_kind)
        return {"exitCode": 126, "durationMs": duration_ms, **ev}
    except OSError as exc:
        sys.stderr.write(f"t3-test-gate: failed to execute command: {exc}\n")
        spawn_kind = "exec-os-error"
        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        ev = analyze_pre_exec_evidence("", str(exc), exit_code=127, duration_ms=duration_ms, spawn_failure_kind=spawn_kind)
        return {"exitCode": 127, "durationMs": duration_ms, **ev}

    child_pgid = proc.pid
    if on_started is not None:
        on_started(child_pgid)

    def _pump(pipe, dest, collector):
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                collector.feed(chunk)
                try:
                    dest.write(chunk)
                    dest.flush()
                except OSError:
                    pass
        finally:
            collector.finish()
            try:
                pipe.close()
            except OSError:
                pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, sys.stdout.buffer, out_collector), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, sys.stderr.buffer, err_collector), daemon=True)
    t_out.start()
    t_err.start()

    def _forward_signal(signum, _frame):
        try:
            os.killpg(child_pgid, signum)
        except OSError:
            pass

    prev_term = signal.signal(signal.SIGTERM, _forward_signal)
    prev_int = signal.signal(signal.SIGINT, _forward_signal)
    try:
        exec_rc = proc.wait()
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    out_b = out_collector.bounded_text()
    err_b = err_collector.bounded_text()
    combined_bounded = out_b + ("\n" if out_b and err_b else "") + err_b
    digest = hashlib.sha256(combined_bounded.encode("utf-8")).hexdigest()
    if exec_rc == 0:
        pre_exec = False
    else:
        started_any = out_collector.saw_test_started or err_collector.saw_test_started
        compile_or_rt = out_collector.saw_compile_or_runtime or err_collector.saw_compile_or_runtime
        usage_any = out_collector.saw_usage_reject or err_collector.saw_usage_reject
        pre_exec = bool(
            isinstance(duration_ms, int)
            and 0 <= duration_ms < MAX_PRE_EXEC_DURATION_MS
            and not started_any
            and not compile_or_rt
            and usage_any
        )
    return {
        "exitCode": exec_rc,
        "durationMs": duration_ms,
        "preExecUsageRejected": pre_exec,
        "outputEvidenceDigest": digest,
        "spawnFailureKind": None,
    }


def _rev_int(rec):
    val = rec.get("gateRevision")
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else None


def _fail_ts(rec):
    return rec.get("diagnosedAt") or rec.get("failedAt") or ""


def _order_key(rec, idx):
    rev = _rev_int(rec)
    return (1 if rev is not None else 0, rev if rev is not None else -1, _fail_ts(rec), idx)


def _pass_satisfies(pass_rec, ob):
    if (pass_rec.get("commandHash") or "") != ob["suiteKey"]:
        return False
    pass_tier = pass_rec.get("actualTier") or pass_rec.get("tier") or "task-full"
    if TIER_RANK.get(pass_tier, 2) < TIER_RANK.get(ob["requiredTier"], 2):
        return False
    p_rev = _rev_int(pass_rec)
    f_rev = ob["minRev"]
    if p_rev is not None and f_rev is not None:
        return p_rev > f_rev
    p_ts = pass_rec.get("recordedAt") or ""
    return bool(p_ts) and p_ts >= ob["minTs"]


def resolve_unsatisfied_obligations(tg, head_sha):
    """Single SSOT obligation resolver shared by state.py, test_gate.py, and mirrored in t3-cr-state.sh (I-26).

    Emits both:
      1) Acyclic invocation-error chain terminal targets (with max requiredTier, terminal correctedTier, max rev/ts)
      2) Every unrecovered non-invocation-error real failure (including intermediate chain nodes)
    """
    failures = [
        (idx, f) for idx, f in enumerate(tg.get("failureHistory") or [])
        if isinstance(f, dict) and f.get("headSha") == head_sha
    ]
    code_defects = [f for _, f in failures if f.get("causeCategory") in CODE_DEFECT_CAUSES]
    if code_defects:
        return {"codeDefects": code_defects, "cycleError": None, "obligations": []}

    # Index latest outgoing invocation-error edge per source commandHash on current HEAD.
    inv_records = [(idx, f) for idx, f in failures if f.get("causeCategory") == "invocation-error"]
    real_records = [(idx, f) for idx, f in failures if f.get("causeCategory") not in CODE_DEFECT_CAUSES and f.get("causeCategory") != "invocation-error"]

    # Map source hash -> list of invocation-error records sorted chronologically
    edges_by_src = {}
    for idx, f in inv_records:
        src = f.get("commandHash") or ""
        edges_by_src.setdefault(src, []).append((idx, f))
    for src in edges_by_src:
        edges_by_src[src].sort(key=lambda pair: _order_key(pair[1], pair[0]))

    raw_obligations = []
    # 1. Resolve each invocation-error record along outgoing edges to its terminal target T
    for idx, start_rec in inv_records:
        visited = set()
        cur_rec = start_rec
        cur_idx = idx
        req_tier = start_rec.get("actualTier") or start_rec.get("tier") or "task-full"
        max_rev = _rev_int(start_rec)
        max_ts = _fail_ts(start_rec)
        sources = [start_rec.get("commandHash") or ""]
        depth = 0
        while True:
            src_hash = cur_rec.get("commandHash") or ""
            tgt_hash = cur_rec.get("correctedCommandHash") or ""
            if not tgt_hash:
                return {"codeDefects": [], "cycleError": "INVOCATION_ERROR_MISSING_CORRECTED_TARGET", "obligations": []}
            if src_hash in visited or tgt_hash == src_hash:
                return {"codeDefects": [], "cycleError": "INVOCATION_CHAIN_CYCLE", "obligations": []}
            visited.add(src_hash)
            depth += 1
            if depth > MAX_CHAIN_DEPTH:
                return {"codeDefects": [], "cycleError": "INVOCATION_CHAIN_CYCLE", "obligations": []}

            cur_tier = cur_rec.get("actualTier") or cur_rec.get("tier") or "task-full"
            req_tier = max_tier_enum(req_tier, cur_tier)
            c_rev = _rev_int(cur_rec)
            if c_rev is not None and (max_rev is None or c_rev > max_rev):
                max_rev = c_rev
            c_ts = _fail_ts(cur_rec)
            if c_ts > max_ts:
                max_ts = c_ts

            # Follow a newer outgoing invocation-error edge from tgt_hash if one exists
            next_candidates = [
                pair for pair in edges_by_src.get(tgt_hash, [])
                if _order_key(pair[1], pair[0]) > _order_key(cur_rec, cur_idx)
            ]
            if not next_candidates:
                if tgt_hash in visited:
                    return {"codeDefects": [], "cycleError": "INVOCATION_CHAIN_CYCLE", "obligations": []}
                tgt_tier = cur_rec.get("correctedTier")
                if tgt_tier not in TIER_RANK:
                    tgt_tier = req_tier
                raw_obligations.append({
                    "kind": "invocation-chain",
                    "suiteKey": tgt_hash,
                    "requiredTier": req_tier,
                    "targetTier": tgt_tier,
                    "minRev": max_rev,
                    "minTs": max_ts,
                    "sourceHashes": list(sources),
                })
                break
            cur_idx, cur_rec = next_candidates[-1]
            sources.append(tgt_hash)

    # 2. Add every real failure (including intermediate nodes in any chain) as an independent obligation
    for _, f in real_records:
        ch = f.get("commandHash") or ""
        t = f.get("actualTier") or f.get("tier") or "task-full"
        raw_obligations.append({
            "kind": "real-failure",
            "suiteKey": ch,
            "requiredTier": t,
            "targetTier": t,
            "minRev": _rev_int(f),
            "minTs": _fail_ts(f),
            "sourceHashes": [ch],
        })

    # Merge obligations targeting the same suiteKey by taking strictest tier & latest rev/ts
    merged = {}
    for ob in raw_obligations:
        key = ob["suiteKey"]
        if key not in merged:
            merged[key] = dict(ob)
            continue
        cur = merged[key]
        cur["requiredTier"] = max_tier_enum(cur["requiredTier"], ob["requiredTier"])
        cur["targetTier"] = max_tier_enum(cur["targetTier"], ob["targetTier"])
        if ob["minRev"] is not None and (cur["minRev"] is None or ob["minRev"] > cur["minRev"]):
            cur["minRev"] = ob["minRev"]
        if ob["minTs"] > cur["minTs"]:
            cur["minTs"] = ob["minTs"]
        if ob["kind"] == "real-failure":
            cur["kind"] = "real-failure"
        for sh in ob["sourceHashes"]:
            if sh not in cur["sourceHashes"]:
                cur["sourceHashes"].append(sh)

    passes = [
        r for r in (tg.get("verifiedFullRuns") or [])
        if isinstance(r, dict) and r.get("headSha") == head_sha
    ]
    unsatisfied = [
        ob for ob in merged.values()
        if not any(_pass_satisfies(p, ob) for p in passes)
    ]
    return {"codeDefects": [], "cycleError": None, "obligations": unsatisfied}


def suite_satisfies_unsatisfied_obligation(tg, head_sha, suite_key):
    if not suite_key:
        return False
    res = resolve_unsatisfied_obligations(tg, head_sha)
    if res["codeDefects"] or res["cycleError"]:
        return False
    return any(ob["suiteKey"] == suite_key for ob in res["obligations"])


def needs_repo_wide_unlock(tg, head_sha, *, target_suite_key=None, target_tier=None):
    res = resolve_unsatisfied_obligations(tg, head_sha)
    if res["codeDefects"] or res["cycleError"]:
        return False
    for ob in res["obligations"]:
        if ob["requiredTier"] == "repo-wide" or ob["targetTier"] == "repo-wide":
            return True
        if target_suite_key and ob["suiteKey"] == target_suite_key and target_tier == "repo-wide":
            return True
    return False
