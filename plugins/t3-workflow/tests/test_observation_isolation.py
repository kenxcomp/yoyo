"""Guard import-time environment capture, early fixture isolation and sentinel stores."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from observation_support import LIMIT, ROOT, STORE_NAME


PLUGINS = ROOT.parent
WORKFLOW = "t3-workflow/"
HELPER = {
    "t3-cr-loop/scripts/test-cr-contributions.py": "ReviewCapture",
    "t3-tri-plan/scripts/test-blind-v2.py": "Blind",
    **{WORKFLOW + path: cls for path, cls in {
        "model-settings/test_bridge.py": "NativeFixture",
        "model-settings/test_launch.py": "LaunchIntegration",
        "model-settings/test_personal_feedback.py": "PersonalFeedback",
        "model-settings/test_research.py": "ResearchPreferencesTest",
        "model-settings/test_settings.py": "PanelTests",
        "observability/test_comparisons.py": "Comparisons",
        "observability/test_contribution.py": "Contributions",
        "observability/test_contribution_races.py": "CaseWrites",
        "observability/test_insights.py": "Insights",
        "observability/test_observations.py": "Observations",
        "observability/test_quality.py": "Quality",
        "recommendations/test_recommendations.py": "Recommendations",
        "retry/test_panel.py": "RetryPanelTests",
        "retry/test_retry.py": "RetryEngine",
        "retry/test_sparse_checkout.py": "SparseCheckout",
        "retry/test_sparse_unit.py": "SparseUnit",
        "tests/fixtures/standing/support.py": "Sandbox",
        "tests/native_bridge_support.py": "BridgeCase",
        "tests/sidebar_support.py": "SidebarFixture",
        "tests/stale_run_support.py": "GateFixture",
        "tests/standing_group_support.py": "GroupFixture",
        "tests/test_cleanup_preferences_unit.py": "Profiles",
        "tests/test_drift.py": "DriftAndWatchdogTest",
        "tests/test_flow.py": "FlowFixture",
        "tests/test_groups.py": "ProjectGroupInvariantsTest",
        "tests/test_install.py": "Installation",
        "tests/test_invocation_error.py": "TestInvocationErrorAC8",
        "tests/test_invocation_error_native.py": "NativeInvocationEvidence",
        "tests/test_kenotex_signal.py": "KenotexSignalTest",
        "tests/test_platform_compat_core.py": "PlatformCore",
        "tests/test_platform_compat_locks.py": "PlatformLocks",
        "tests/test_platform_compat_process.py": "NativeLaunch",
        "tests/test_platform_compat_security.py": "PlatformSecurity",
        "tests/test_platform_compat_unit.py": "PlatformCompatUnitBase",
        "tests/test_policy.py": "Policy",
        "tests/test_preferences_native.py": "NativePreferences",
        "tests/test_reconcile.py": "ReconcileSuiteTest",
        "tests/test_sidebar_unit.py": "RepositoryCase",
        "tests/test_standing_store.py": "StandingCase",
        "tests/test_stop_guard.py": "StopGuardSuiteTest",
        "tests/test_test_gate.py": "WorkflowTestGateIntegrationTests",
        "tests/test_transport.py": "TransportSuiteTest",
        "tests/test_windows_ci_manifest.py": "WindowsCiManifest",
        "tests/observation_support.py": "ObservationFixture",
        "tests/test_wip_unit.py": "StoreCase",
    }.items()},
}

EXEMPT = {WORKFLOW + path: (tuple(classes.split()), reason) for path, classes, reason in (
    ("benchmarks/test_replay.py", "Replay", "in-memory benchmark replay"),
    ("model-settings/test_launch.py", "LaunchTests", "panel with mocked Popen"),
    ("observability/test_review_stats.py", "ReviewStats", "in-memory rollups"),
    ("tests/test_autonomous_audit.py", "ViewModel OfflinePage", "view model and offline rendering"),
    ("tests/test_build_evidence.py", "SharedObligations", "evaluates shared obligation fixtures in memory"),
    ("tests/test_build_outputs_unit.py", "Fixture DiskFixture AuditTests CorrectionTests FindingTests HookTests PathTests "
     "ReaderTests RootCommandTests RowTests ScanTests VerdictTests", "Fixture.setUp sets its own temporary HOME first"),
    ("tests/test_cross_repo.py", "CoordinatorIntakeTests", "reads skill text"),
    ("tests/test_cross_repo_unit.py", "Files ListingTests NameTests ReadTests LeadTests PayloadTests ProbeTests ShapeTests", "file fixtures, transport probes and validators"),
    ("tests/test_heavy_build_unit.py", "Recognition PolicyOrder Evidence ReadingKeys", "command recognition, policy layers and evidence in memory"),
    ("tests/test_host_response_unit.py", "Projects ListingRows Headers Messages", "pure decoder of host answers"),
    ("tests/test_kerrigan_delivery.py", "Passing Wording", "in-memory Autonomous Mode filter, reads skill text"),
    ("tests/test_kerrigan_unit.py", "Filter Doorbells Tokens", "in-memory filter, message texts and token rules"),
    ("tests/test_loopback_unit.py", "LoopbackHelpers", "loopback helpers"),
    ("tests/test_native_bridge_contract.py", "Tables CommandLine Examples Messages",
     "compares the reference with the code in memory, every CLI child has its own HOME"),
    ("tests/test_native_bridge_unit.py", "Framing Leases Detection Confirming", "in-memory parsers, leases and confirmations"),
    ("tests/test_peer_inquiry_unit.py", "CanonicalIds ClosedShapes Gates Probing", "validators and resource probes"),
    ("tests/test_platform_compat_process.py", "ProcessContracts",
     "pure in-memory observe table, signal delivery, and fake-launch timeout contracts"),
    ("tests/test_process_identity_native.py", "NativeProcessIdentity",
     "pure in-memory synthetic process ownership proofs"),
    ("tests/test_project_groups.py", "BootstrapStrategyInheritanceTest", "setUp sets its own temporary HOME first"),
    ("tests/test_retirement_listing_unit.py", "RunCounts Pages ActiveChildren Projects RecordedProjects Unit",
     "read-only inventory and in-memory projections"),
    ("tests/test_retirement_plan_unit.py", "PlanFacts", "comparison of in-memory plan facts"),
    ("tests/test_retirement_unit.py", "ArchivePredicate", "in-memory archive decisions"),
    ("tests/test_routing_diagrams.py", "RoutingDiagrams", "reads rendered routing documentation"),
    ("tests/test_run_diagnostics_unit.py", "Case Deadlines Recovery Probing Notifications",
     "run records and a process table in memory"),
    ("tests/test_settlement_unit.py", "Ownership ReceiptState Reaching GroupChanges", "in-memory settlement facts"),
    ("tests/test_sidebar_unit.py", "ExtractedRulesTest ObservationsTest", "in-memory sidebar facts and observations"),
    ("tests/test_stale_run_review_unit.py", "Ownership Launcher Reports Aborts",
     "ownership proofs, reports and aborts in memory, the only children are Git, sh, cat, ps and the launcher of a run"),
    ("tests/test_stale_run_unit.py", "LeaseRules GateFixture TimeLimits Pauses PauseSlots PlatformParsers Structure",
     "lease rules, parsers and pause slots, the only children are Git"),
    ("tests/test_standing_group_rules.py", "PermitFormTest", "in-memory permit validation"),
    ("tests/test_test_gate.py", "ClassifierTests", "command classification only"),
    ("tests/test_test_scope.py", "ScopeTests", "starts only Git and the read-only scope helper"),
    ("tests/test_visual_gate_regressions.py", "Schema", "reads one shipped schema"),
    ("tests/test_visual_gate_unit.py", "Temporary PlanBlock Images Fingerprint Verdict Coverage Regression Release Trace",
     "visual gate modules on temporary files and repositories, the only CLI child has its own HOME"),
    ("tests/test_webpanel.py", "Shell Launch", "panel protocol fakes and harmless server or browser launch"),
    ("tests/test_worker_observations_unit.py", "Case Inputs Freshness Scope Liveness RunOrder",
     "saved host answers in temporary files"),
    ("tests/test_wip_unit.py", "Allocation TicketKey Classification Registration ReleasePredicate",
     "scheduling rules on an in-memory registry"),
    ("tests/test_observation_isolation.py", "ObservationIsolation", "every child has an explicit sentinel environment"),
)}

SHELL = {
    "t3-cr-loop/scripts/test-t3-cr-context.sh",
    "t3-cr-loop/scripts/test-t3-cr-standing.sh",
    "t3-cr-loop/scripts/test-t3-cr-state.sh",
    "t3-tri-plan/scripts/test-t3-tri-plan.sh",
    WORKFLOW + "scripts/test-t3-autonomous-state.sh",
    WORKFLOW + "scripts/test-t3-handoff.sh",
    WORKFLOW + "scripts/test-t3-workflow-state.sh",
}
SCRIPT_EXEMPT = {
    "t3-tri-plan/scripts/test-review-budget.pl": "pure review-budget calculations",
    WORKFLOW + "model-settings/test_i18n.mjs": "localization and catalog consistency",
    WORKFLOW + "tests/test_autonomous_panel_web.mjs": "browser rendering using in-memory responses",
}
NON_TEST = {WORKFLOW + "policy/test_gate.py", WORKFLOW + "policy/test_scope.py"}
AC8_FILE = WORKFLOW + "tests/test_invocation_error.py"
AC8_CLASS = "TestInvocationErrorAC8"
AC8_METHOD = "test_reclassify_legacy_requires_verified_evidence_file"
STORE_FAILURE = "isolated fixtures must leave the sentinel observation store empty"


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return call_name(node.value) + "." + node.attr
    if isinstance(node, ast.Call):
        return call_name(node.func) + "()"
    return ""


class ClassTable:
    def __init__(self, trees):
        self.trees = trees
        self.classes = {(path, node.name): node for path, tree in trees.items()
                        for node in tree.body if isinstance(node, ast.ClassDef)}
        self.modules = {}
        for path in trees:
            self.modules.setdefault(Path(path).stem, []).append(path)
            if "/tests/" in path:
                module = path.split("/tests/", 1)[1][:-3].replace("/", ".")
                self.modules.setdefault(module, []).append(path)
        self.imports = {}
        for path, tree in trees.items():
            aliases = self.imports[path] = {}
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.module:
                    for alias in node.names:
                        aliases[alias.asname or alias.name] = (node.module, alias.name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        aliases[alias.asname or alias.name] = (alias.name, "")

    def resolve(self, path, expression):
        base, dot, name = call_name(expression).partition(".")
        if (path, base) in self.classes and not dot:
            return (path, base)
        module, imported = self.imports[path].get(base, ("", ""))
        if imported:
            module = ".".join(filter(None, (module, imported))) if dot else module
            name = name if dot else imported
        candidates = {(other, name) for other in self.modules.get(module, []) if (other, name) in self.classes}
        local = {item for item in candidates if Path(item[0]).parent == Path(path).parent}
        if len(local) == 1:
            return next(iter(local))
        if len(candidates) == 1:
            return next(iter(candidates))
        providers = set(self.modules.get(module, []))
        if len(providers) == 1:
            provider = next(iter(providers))
            if provider != path and name in self.imports[provider]:
                return self.resolve(provider, ast.Name(id=name))
        return None

    def parents(self, key):
        return [parent for base in self.classes[key].bases if (parent := self.resolve(key[0], base)) is not None]

    def is_test_case(self, key):
        for base in self.classes[key].bases:
            name = call_name(base)
            root, _, attr = name.partition(".")
            module, imported = self.imports[key[0]].get(root, ("", ""))
            if name in ("unittest.TestCase", "TestCase", "unittest.IsolatedAsyncioTestCase") or (
                    module == "unittest" and (imported or attr) in ("TestCase", "IsolatedAsyncioTestCase")):
                return True
        return any(self.is_test_case(parent) for parent in self.parents(key))

    def setup_kind(self, method, path):
        first = method.body[0]
        expr = first.value if isinstance(first, (ast.Expr, ast.Assign, ast.AnnAssign)) else None
        if not isinstance(expr, ast.Call):
            return None
        name = call_name(expr.func)
        if name == "isolate_home" and self.imports[path].get(name) == ("home_isolation", name):
            return "helper"
        if name in ("super().setUp", "super().setUpClass"):
            return "parent"
        if isinstance(expr.func, ast.Attribute) and expr.func.attr == method.name:
            parent = self.resolve(path, expr.func.value)
            if parent and self.category(parent) in ("helper", "fixture"):
                return "parent"
        return None

    def category(self, key):
        path, name = key
        if HELPER.get(path) == name:
            return "helper"
        if name in EXEMPT.get(path, ((), ""))[0]:
            return "exempt"
        parents = [self.category(parent) for parent in self.parents(key)]
        if "helper" in parents or "fixture" in parents:
            return "fixture"
        return None

    def issues(self, key):
        path, name = key
        category = self.category(key)
        methods = [method for method in self.classes[key].body if isinstance(method, ast.FunctionDef)
                   and method.name in {"setUp", "setUpClass"}]
        modes = {self.setup_kind(method, path) for method in methods}
        issues = []
        if category == "helper" and "helper" not in modes and not (
                "parent" in modes and any(self.category(parent) in ("helper", "fixture")
                                           and not self.issues(parent) for parent in self.parents(key))):
            issues.append(f"{path}:{name} lacks early isolate_home")
        if category == "fixture" and None in modes:
            issues.append(f"{path}:{name} runs setup before verified fixture isolation")
        if category is None:
            issues.append(f"{path}:{name} is unclassified")
        if category != "exempt" and self.stale_environment(key):
            issues.append(f"{path}:{name} uses an environment captured before fixture isolation")
        return issues

    def stale_environment(self, key):
        path, _ = key
        scopes = (self.trees[path], self.classes[key])
        for scope in scopes:
            for statement in scope.body:
                if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
                    continue
                names = {call_name(node) for node in ast.walk(statement.value)}
                if "os.environ" not in names:
                    continue
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                captured = {call_name(target) for target in targets}
                if any(isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)
                       and (call_name(node) in captured or
                            (isinstance(node, ast.Attribute) and node.attr in captured and scope is scopes[1]))
                       for node in ast.walk(self.trees[path])):
                    return True
        return False


def entry_points():
    for directory, subdirectories, names in os.walk(PLUGINS):
        subdirectories[:] = [part for part in subdirectories if part not in
                             {"kerrigan", "buildoutputs", "visual-judge", "visual_judge",
                              "node_modules", "__pycache__"} and not part.startswith(".")]
        for name in names:
            path = Path(directory, name)
            relative = path.relative_to(PLUGINS).as_posix()
            if name.startswith("test") and path.suffix in {".py", ".sh", ".mjs", ".js", ".pl"}:
                if relative not in NON_TEST and not any(part in name for part in ("visual-judge", "visual_judge")):
                    yield relative


def python_sources():
    paths = {path for path in entry_points() if path.endswith(".py")} | HELPER.keys()
    paths.update(path.relative_to(PLUGINS).as_posix() for path in (ROOT / "tests").glob("*support.py"))
    return {path: ast.parse((PLUGINS / path).read_text(encoding="utf-8")) for path in paths}


def shell_issues(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    marker = 'export HOME="$TMP/home"'
    if marker not in lines:
        return ["missing temporary HOME export"]
    boundary = lines.index(marker)
    before, body = [], False
    for line in lines[:boundary]:
        # The body of a function definition does not run here. A one-line definition is checked by its first word.
        if body or re.fullmatch(r"[A-Za-z_]\w*\s*\(\s*\)\s*\{", line):
            body = line != "}"
        elif line.strip() and not line.lstrip().startswith("#"):
            before.append(line.strip())
    if not any(line.startswith("TMP=$(mktemp ") for line in before):
        return ["the HOME export must follow mktemp"]
    allowed = re.compile(r'^(?:set\s|trap\s|mkdir\s|[A-Za-z_]\w*\s*\(\s*\)|(?:export\s+)?[A-Za-z_]\w*=)')
    if any(not allowed.match(line) for line in before):
        return ["a command executes before HOME isolation"]
    if not any(re.match(r'^mkdir -p "\$HOME(?:/[^"]*)?"', line.strip()) for line in lines[boundary + 1:]):
        return ["the temporary HOME is not created"]
    return []


class ObservationIsolation(unittest.TestCase):
    def test_every_test_class_is_classified(self):
        table = ClassTable(python_sources())
        expected = {(path, name) for path, name in HELPER.items()}
        expected |= {(path, name) for path, (names, _) in EXEMPT.items() for name in names}
        self.assertEqual(expected - table.classes.keys(), set(), "the guard table must name existing classes")
        problems = []
        for key in sorted(table.classes):
            if table.is_test_case(key):
                problems.extend(table.issues(key))
        non_python = {path for path in entry_points() if not path.endswith(".py")}
        self.assertEqual(non_python, SHELL | SCRIPT_EXEMPT.keys(), "all executable test scripts must be classified")
        for path in sorted(SHELL):
            problems.extend(f"{path}: {issue}" for issue in shell_issues(PLUGINS / path))
        self.assertEqual(problems, [], "the guard must require early fixture isolation and classify every test")

    def sentinel(self, module, names, override, *, copy=None):
        with tempfile.TemporaryDirectory(prefix="observation-sentinel-") as temp:
            home = Path(temp).resolve()
            prefs = home / ".config/t3-workflow/strategy.json"
            prefs.parent.mkdir(parents=True)
            prefs.write_text(json.dumps(dict(v=1, metrics=True, global_layer={}, project={}, thread={}, task={})))
            prefs.chmod(0o600)
            env = {key: val for key, val in os.environ.items() if not key.startswith(("GIT_", "T3_", "XDG_"))}
            env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                       XDG_DATA_HOME=str(home / ".local/share"),
                       PYTHONPATH=os.pathsep.join(map(str, (module.parent, ROOT / "tests", ROOT))))
            if override is not None:
                env["T3_WORKFLOW_METRICS"] = override
            if copy is not None:
                source = home / module.name
                source.write_text(copy, encoding="utf-8")
                workdir = home
            else:
                workdir = module.parent
            result = subprocess.run([sys.executable, "-B", "-m", "unittest", "-v", *names],
                                    cwd=workdir, env=env, capture_output=True, text=True, timeout=LIMIT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            store = home / STORE_NAME
            return [str(path.relative_to(store)) for path in store.rglob("*")]

    def test_sentinel_store_stays_empty(self):
        module = PLUGINS / AC8_FILE
        name = f"{module.stem}.{AC8_CLASS}.{AC8_METHOD}"
        leaked = {override: self.sentinel(module, [name], override) for override in (None, "1")}
        self.assertEqual({key: len(paths) for key, paths in leaked.items()}, {None: 0, "1": 0}, STORE_FAILURE)
        table = ClassTable(python_sources())
        for fixture in sorted(HELPER.items()):
            if fixture[0] == AC8_FILE:
                continue
            samples = self.fixture_samples(table, fixture)
            self.assertTrue(samples, f"no runtime test exercises {fixture}")
            path, cls, method = samples[0]
            module = PLUGINS / path
            name = f"{module.stem}.{cls}.{method}"
            for override in (None, "1"):
                with self.subTest(file=module.name, test=name, override=override):
                    self.assertEqual(self.sentinel(module, [name], override), [], STORE_FAILURE)

    @staticmethod
    def fixture_samples(table, fixture):
        def inherits(key):
            return key == fixture or any(inherits(parent) for parent in table.parents(key))

        samples = []
        for key, cls in table.classes.items():
            if key[0].endswith("/test_observation_isolation.py") or not inherits(key):
                continue
            for method in cls.body:
                if isinstance(method, ast.FunctionDef) and method.name.startswith("test_"):
                    samples.append((len(list(ast.walk(method))), *key, method.name))
        return [row[1:] for row in sorted(samples)]

    def test_guard_rejects_unisolated_copies(self):
        module = PLUGINS / AC8_FILE
        raw = module.read_text()
        # A relocated copy must still resolve the actual plugin scripts.
        raw = raw.replace("Path(__file__).resolve().parents[1]", f"Path({str(ROOT)!r})")
        tree = ast.parse(raw)
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == AC8_CLASS)
        setup = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "setUp")
        lines = raw.splitlines(keepends=True)
        first = lines[setup.body[0].lineno - 1]
        if "isolate_home(" in first:
            del lines[setup.body[0].lineno - 1]
        base = "".join(lines)
        no_site = ast.parse(base)
        setup = next(node for node in ast.walk(no_site) if isinstance(node, ast.FunctionDef) and node.name == "setUp")
        lines = base.splitlines(keepends=True)
        start = setup.body[0].lineno - 1
        end = setup.end_lineno
        helper = "        isolate_home(self, metrics=True)\n"
        prefix = "from home_isolation import isolate_home\n"
        control = prefix + "".join(lines[:start] + [helper] + lines[start:])

        def issues(source):
            table = ClassTable({AC8_FILE: ast.parse(source)})
            return [issue for key in table.classes if table.is_test_case(key) for issue in table.issues(key)]

        name = f"{module.stem}.{AC8_CLASS}.{AC8_METHOD}"
        removed = base
        late_gate = (
            "        result = _cli(self.repo, 'record-full-failure', '--command', 'pytest --bad-opt', "
            "'--tier', 'task-full', '--exit-code', '2')\n"
            "        self.assertEqual(result.returncode, 0, result.stderr)\n"
        )
        # Restore a fresh fixture after the deliberately early recorder so the
        # original test still runs the real legacy reclassification sequence.
        late = prefix + "".join(lines[:end]) + late_gate + helper + (
            "        shutil.rmtree(self.tmp)\n" + "".join(lines[start:end]) + "".join(lines[end:]))
        stale = control.replace("def _cli(cwd, *args):\n", "EARLY_ENV = dict(os.environ)\n\ndef _cli(cwd, *args):\n")
        stale = re.sub(r"(def _cli\(cwd, \*args\):\n    env = )[^\n]+", r"\1EARLY_ENV", stale)
        deleted = prefix + "".join(lines[:setup.lineno - 1] + lines[end:])
        added = control + """

class UnisolatedGate(unittest.TestCase):
    def test_real_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            repo, *_ = _init_repo(temp)
            result = _cli(repo, "record-full-failure", "--command", "pytest --bad-opt",
                          "--tier", "task-full", "--exit-code", "2")
            self.assertEqual(result.returncode, 0, result.stderr)
"""
        for label, copy, cls_name, test in (
            ("removed helper", removed, AC8_CLASS, name),
            ("late helper", late, AC8_CLASS, name),
            ("captured environment", stale, AC8_CLASS, name),
            ("deleted setup", deleted, AC8_CLASS, None),
            ("additional class", added, "UnisolatedGate", f"{module.stem}.UnisolatedGate.test_real_gate"),
        ):
            with self.subTest(label):
                self.assertTrue(any(cls_name in problem for problem in issues(copy)),
                                "the isolation guard must name each unisolated class")
                if test:
                    self.assertTrue(self.sentinel(module, [test], "1", copy=copy),
                                    "the real recorder in an unisolated control must reach the sentinel")
        self.assertEqual(issues(control), [])
        for override in (None, "1"):
            with self.subTest(override=override):
                self.assertEqual(self.sentinel(module, [name], override, copy=control), [], STORE_FAILURE)
        self.assertEqual(issues(raw), [],
                         "the unchanged invocation-error fixture must provide the approved early isolation")
