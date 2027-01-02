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

# Methods excluded only on Windows (POSIX-only checks that still run on POSIX CI).
WIN32_ONLY_EXCLUDED_METHODS = {
    ("test_platform_compat_security", "PlatformSecurity"): frozenset(
        {"test_posix_private_modes_and_symlink_rejection"}
    ),
    ("test_platform_compat_unit", "LocksAndSecurityPosixUnitTests"): frozenset(
        {
            "test_publish_immutable_bytes_posix_link_error_leaves_destination_absent",
            "test_read_checked_bytes_rejects_fifo_without_blocking",
        }
    ),
    ("test_platform_compat_unit", "AdoptedModulesUnitTests"): frozenset(
        {
            "test_manage_hooks_preserves_0600_mode_on_install_and_uninstall",
            "test_posix_symlinked_ancestors_and_windows_mode_rejection",
        }
    ),
}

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


def _is_win32_skip_decorator(dec):
    """Return True if decorator AST node is @unittest.skipIf(sys.platform == 'win32', ...) or @skip(...)."""
    if not isinstance(dec, ast.Call):
        return False
    func = dec.func
    name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
    if name == "skip":
        return True
    if name != "skipIf" or not dec.args:
        return False
    cond = dec.args[0]
    if isinstance(cond, ast.Compare) and len(cond.ops) == 1 and isinstance(cond.ops[0], ast.Eq):
        left, right = cond.left, cond.comparators[0]
        is_platform = (
            isinstance(left, ast.Attribute)
            and isinstance(left.value, ast.Name)
            and left.value.id == "sys"
            and left.attr == "platform"
        )
        is_win32 = isinstance(right, ast.Constant) and right.value == "win32"
        return is_platform and is_win32
    return False


def _calls_skip_test(fn_node):
    for node in ast.walk(fn_node):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "skipTest":
                return True
    return False


def check_no_win32_skipped_targets():
    """Verify no test selected for win32 carries a win32 skipIf decorator or runtime skipTest()."""
    suite, _ = build_suite(platform="win32")
    selected = {}
    for test in _iter_tests(suite):
        mod_name = test.__class__.__module__
        cls_name = test.__class__.__name__
        method_name = getattr(test, "_testMethodName", "")
        selected.setdefault(mod_name, set()).add((cls_name, method_name))

    violations = []
    for mod_name, pairs in sorted(selected.items()):
        path = TESTS_DIR / f"{mod_name}.py"
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if not isinstance(item, ast.FunctionDef):
                    continue
                if (node.name, item.name) not in pairs:
                    continue
                if any(_is_win32_skip_decorator(d) for d in item.decorator_list):
                    violations.append(f"{mod_name}.{node.name}.{item.name} has win32 skip decorator")
                if _calls_skip_test(item):
                    violations.append(f"{mod_name}.{node.name}.{item.name} calls skipTest()")
    return violations


def build_suite(loader=None, *, platform=None):
    """Resolve every manifest entry into a single TestSuite, failing closed on empty or missing targets."""
    target_platform = sys.platform if platform is None else platform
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
            kept = []
            seen_by_cls = {}
            for test in tests:
                if test.__class__.__name__ == "_FailedTest":
                    raise AssertionError(f"manifest target {mod_name} failed to load: {test.id()}")
                cls_name = test.__class__.__name__
                method_name = getattr(test, "_testMethodName", "")
                excluded = set(excluded_map.get(cls_name, frozenset()))
                if target_platform == "win32":
                    excluded |= set(WIN32_ONLY_EXCLUDED_METHODS.get((mod_name, cls_name), frozenset()))
                if method_name in excluded:
                    seen_by_cls.setdefault(cls_name, set()).add(method_name)
                    continue
                kept.append(test)
            expected_by_cls = {cls: set(methods) for cls, methods in excluded_map.items()}
            if target_platform == "win32":
                for (m, cls), methods in WIN32_ONLY_EXCLUDED_METHODS.items():
                    if m == mod_name:
                        expected_by_cls.setdefault(cls, set()).update(methods)
            for cls, expected in expected_by_cls.items():
                missing = expected - seen_by_cls.get(cls, set())
                if missing:
                    raise AssertionError(
                        f"manifest target {mod_name}.{cls} excluded non-existent methods: {sorted(missing)}"
                    )
            if not kept:
                raise AssertionError(f"manifest target {mod_name} resolved 0 tests")
            root_suite.addTests(kept)
            counts[mod_name] = len(kept)
            continue

        for cls_name in classes:
            target = f"{mod_name}.{cls_name}"
            loaded = loader.loadTestsFromName(target)
            excluded = set(excluded_map.get(cls_name, frozenset()))
            if target_platform == "win32":
                excluded |= set(WIN32_ONLY_EXCLUDED_METHODS.get((mod_name, cls_name), frozenset()))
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

    violations = check_no_top_level_fcntl() + check_no_win32_skipped_targets()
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
