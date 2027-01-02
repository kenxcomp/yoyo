"""Checked-in native Windows CI target manifest and strict runner (Part of #70 / I-101 D10).

Run from `plugins/t3-workflow/`:
  - Windows PowerShell: `$env:PYTHONPATH = ".;tests"; python -B tests/windows_ci_manifest.py --strict-no-skips`
  - POSIX: `PYTHONPATH=".:tests" python3 -B tests/windows_ci_manifest.py`
"""
import argparse
import ast
from pathlib import Path
import sys
import unittest

WORKFLOW_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent

# Exact Native Windows CI Target & Exclusion Table from design.md.
# Each entry is (module_name, included_classes_or_None, excluded_methods_by_class).
NATIVE_WINDOWS_TARGETS = (
    ("test_platform_compat_security", None, {}),
    ("test_platform_compat_locks", None, {}),
    ("test_platform_compat_process", None, {}),
    ("test_platform_compat_core", None, {}),
    ("test_platform_compat_unit", None, {}),
    ("test_windows_ci_manifest", None, {}),
    ("test_test_gate", ("ClassifierTests",), {}),
    ("test_heavy_build_unit", ("Recognition", "PolicyOrder", "RunLimits", "Evidence"), {}),
    ("test_run_diagnostics_unit", None, {}),
    (
        "test_stale_run_unit",
        ("LeaseRules", "TimeLimits", "PauseSlots", "EndedLeader", "PlatformParsers", "Structure"),
        {},
    ),
    (
        "test_run_watchdog_unit",
        (
            "LimitSources",
            "Activity",
            "Report",
            "Supervision",
            "Publication",
            "Records",
            "Recovery",
            "Writers",
            "EndOfRun",
        ),
        {
            "Writers": frozenset({"test_stalled_reader_drops_the_oldest_and_counts_all"}),
            "EndOfRun": frozenset(
                {
                    "test_ended_leader_with_a_living_helper",
                    "test_unconfirmed_end_claims_no_lease_and_no_diagnosis",
                }
            ),
        },
    ),
    ("test_cleanup_preferences_unit", None, {}),
    ("test_process_identity_native", None, {}),
    ("test_invocation_error_native", None, {}),
    ("test_preferences_native", None, {}),
)

# Documented POSIX-only skips allowed when running the Windows manifest on non-Windows hosts.
WINDOWS_ONLY_SKIP_REASONS = frozenset(
    {
        "Windows NTFS ACLs",
        "Windows kernel delete sharing",
        "Windows Job Object accounting",
        "Windows STARTUPINFOEX handle inheritance",
    }
)


def _iter_tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_tests(item)
        else:
            yield item


def check_no_top_level_fcntl():
    """Verify none of the listed native Windows test modules import `fcntl` at module top level."""
    violations = []
    for mod_name, _, _ in NATIVE_WINDOWS_TARGETS:
        path = TESTS_DIR / f"{mod_name}.py"
        if not path.is_file():
            violations.append(f"missing test module file: {path.name}")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "fcntl":
                        violations.append(f"{path.name}:{node.lineno} imports fcntl at top level")
            elif isinstance(node, ast.ImportFrom) and node.module == "fcntl":
                violations.append(f"{path.name}:{node.lineno} imports from fcntl at top level")
    return violations


def build_suite(loader=None):
    """Resolve every manifest entry into a single TestSuite, failing closed on empty or missing targets."""
    for entry in (str(WORKFLOW_ROOT), str(TESTS_DIR)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    loader = loader or unittest.TestLoader()
    root_suite = unittest.TestSuite()
    counts = {}

    for mod_name, classes, excluded_map in NATIVE_WINDOWS_TARGETS:
        if classes is None:
            loaded = loader.loadTestsFromName(mod_name)
            tests = list(_iter_tests(loaded))
            if not tests:
                raise AssertionError(f"manifest target {mod_name} resolved 0 tests")
            for test in tests:
                if test.__class__.__name__ == "_FailedTest":
                    raise AssertionError(f"manifest target {mod_name} failed to load: {test.id()}")
            root_suite.addTests(tests)
            counts[mod_name] = len(tests)
            continue

        for cls_name in classes:
            target = f"{mod_name}.{cls_name}"
            loaded = loader.loadTestsFromName(target)
            excluded = excluded_map.get(cls_name, frozenset())
            kept = []
            seen_excluded = set()
            for test in _iter_tests(loaded):
                if test.__class__.__name__ == "_FailedTest":
                    raise AssertionError(f"manifest target {target} failed to load: {test.id()}")
                method_name = getattr(test, "_testMethodName", "")
                if method_name in excluded:
                    seen_excluded.add(method_name)
                    continue
                kept.append(test)
            missing_exclusions = excluded - seen_excluded
            if missing_exclusions:
                raise AssertionError(
                    f"manifest target {target} excluded non-existent methods: {sorted(missing_exclusions)}"
                )
            if not kept:
                raise AssertionError(f"manifest target {target} resolved 0 tests")
            root_suite.addTests(kept)
            counts[target] = len(kept)

    return root_suite, counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run or validate the native Windows CI test manifest.")
    parser.add_argument("--validate-only", action="store_true", help="Resolve targets and check imports only.")
    parser.add_argument(
        "--strict-no-skips",
        action="store_true",
        help="Fail if ANY test is skipped (required on Windows CI; on POSIX allows documented Windows-only skips).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose unittest output.")
    args = parser.parse_args(argv)

    violations = check_no_top_level_fcntl()
    if violations:
        for v in violations:
            print(f"MANIFEST ERROR: {v}", file=sys.stderr)
        return 2

    suite, counts = build_suite()
    total = sum(counts.values())
    print(f"Resolved {len(counts)} manifest targets ({total} tests).")
    if args.validate_only:
        return 0

    runner = unittest.TextTestRunner(verbosity=2 if args.verbose else 1)
    result = runner.run(suite)
    if not result.wasSuccessful():
        return 1

    if result.skipped:
        if args.strict_no_skips or sys.platform == "win32":
            print(f"FAIL: {len(result.skipped)} unexpected skipped test(s):", file=sys.stderr)
            for test, reason in result.skipped:
                print(f"  SKIP {test.id()}: {reason}", file=sys.stderr)
            return 1
        unexpected = [
            (test.id(), reason)
            for test, reason in result.skipped
            if reason not in WINDOWS_ONLY_SKIP_REASONS
        ]
        if unexpected:
            print("FAIL: undocumented skipped test(s) on POSIX:", file=sys.stderr)
            for tid, reason in unexpected:
                print(f"  SKIP {tid}: {reason}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
