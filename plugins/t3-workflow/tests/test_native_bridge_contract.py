"""The contract reference and the operation tables name the same routes, actions, fields, codes and messages."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "model-settings")]

from kerrigan import store
from nativebridge import STATUS, capability, contexts, control, envelope, hub, operations, router

REFERENCE = (ROOT / "references/native-ui-bridge.md").read_text(encoding="utf-8")
SCRIPT = ROOT / "scripts/t3-native-bridge.py"
SERVICE = SimpleNamespace(instance="sample-instance")
# Where the reference describes the actions of a module.
SECTIONS = {"hub": "### 9.1", "groups": "### 9.2", "audit": "### 9.3", "retry": "### 9.4", "models": "### 9.5"}


def section(start):
    """The text from one heading to the next one of the same or a higher level."""
    level = start.partition(" ")[0]
    text = REFERENCE.partition("\n" + start)[2]
    return re.split(rf"\n#{{1,{len(level)}}} ", text)[0]


def rows(text, first):
    """The cells of the table whose header starts with `first`."""
    lines = iter(text.splitlines())
    next(line for line in lines if line.startswith(f"| {first} |"))
    next(lines)
    found = []
    for line in lines:
        if not line.startswith("|"):
            break
        found.append([cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line)[1:-1]])
    return found


def code(text):
    return re.findall(r"`([^`]+)`", text)


def fields(text):
    """The field names of every `{…}` on the outer level, and of an optional `name: {…}` beside it."""
    beside = set(re.findall(r"`(\w+): \{", text))
    flat = re.sub(r": (\[\{[^}]*\}\]|\{[^}]*\})", "", text)
    return beside | {name.partition(":")[0].strip() for part in re.findall(r"\{([^}]*)\}", flat)
                     for name in part.split(",") if name.strip()}


def names(spec):
    return {name.rstrip("?~") for name in spec}


def examples():
    return [json.loads(text) for text in re.findall(r"```json\n(.*?)```", REFERENCE, re.S)]


def example(*wanted):
    return next(value for value in examples() if set(wanted) <= set(value))


def described():
    """{module: {action: (target fields, params, whether `expected` is given)}} as the reference has it."""
    found = {}
    hub_rows = rows(section(SECTIONS["hub"]), "Action")
    bare = {"request.instruction", "enable.instruction", "chat.link"}
    found["hub"] = {code(name)[0]: (fields(target), fields(params), code(name)[0] not in bare)
                    for name, target, params, _result in hub_rows}
    for module in ("groups", "audit", "retry", "models"):
        text = section(SECTIONS[module])
        common = re.search(r"^`POST /v1/\w+/action`(.*)$", text, re.M)[1]
        target = fields(common) or set(code(common))
        found[module] = {}
        for name, *cells in rows(text, "Action"):
            more, params, expected = {"groups": ("", "", cells[0]), "audit": cells}.get(module, ("", *cells))
            params = found[module]["adopt.prepare"][1] if "the same `params`" in params else fields(params)
            found[module][code(name)[0]] = (target | set(code(more)), params, "expected" in expected or (
                module != "groups" and bool(expected)))
    return found


class Tables(unittest.TestCase):
    def test_the_error_codes(self):
        found = {}
        for status, codes in rows(REFERENCE, "HTTP"):
            numbers = [int(number) for number in re.findall(r"\b[45][0-9]{2}\b", status)]
            listed = [name for name in code(codes) if name != "conflict"]
            found.update(zip(listed, numbers if len(numbers) > 1 else numbers * len(listed)))
        self.assertEqual(found, STATUS)

    def test_every_refusal_of_the_code_is_in_the_table(self):
        # Section 3 names two more codes, which only the control socket gives.
        known = {*STATUS, "frontend_changed", "frontend_not_configured"}
        for path in sorted((ROOT / "nativebridge").glob("*.py")):
            for name in re.findall(r'Refused\(\s*"([^"]+)"', path.read_text(encoding="utf-8")):
                self.assertIn(name, known, path.name)

    def test_the_actions_with_their_fields(self):
        found = described()
        self.assertEqual({name: set(rows_) for name, rows_ in found.items()},
                         {name: set(rows_) for name, rows_ in router.ACTIONS.items()})
        for module, actions in router.ACTIONS.items():
            for name, spec in actions.items():
                with self.subTest(module=module, action=name):
                    self.assertEqual((names(spec.target), names(spec.params), spec.expected), found[module][name])
                    kind = (router.PREPARE if name.endswith(".prepare") else
                            router.INSTRUCT if name.endswith(".instruction") or name == "chat.link" else router.WRITE)
                    self.assertEqual(spec.kind, kind)

    def test_the_routes(self):
        listed = set(re.findall(r"`(GET|POST) (/v1/[a-z/{}]+)`", REFERENCE))
        known = {("GET", path) for path in router.READS} | {("GET", "/v1/operations/{id}")}
        known |= {("POST", path) for path in ("/v1/contexts", "/v1/consumer")}
        known |= {("POST", f"/v1/{module}/action") for module in router.ACTIONS}
        self.assertEqual(listed, known)
        for module, start in SECTIONS.items():
            line = re.search(rf"^`GET /v1/{module}`(.*?)\.(?: |$)", section(start), re.M)[1]
            spec = router.READS[f"/v1/{module}"]
            self.assertEqual(set(code(line)), {*spec.required, *spec.optional}, module)

    def test_the_control_operations(self):
        found = {}
        for name, given, _reply in rows(REFERENCE, "`op`"):
            found[code(name)[0]] = set(code(given))
        self.assertEqual(found, {name: {*needed, *more} for name, (needed, more) in control.OPERATIONS.items()})

    def test_the_reasons_of_the_detection(self):
        listed = [code(reason)[0] for _case, reason in rows(section("## 8."), "Observation")]
        source = (ROOT / "nativebridge/capability.py").read_text(encoding="utf-8").partition("reasons = (")[2]
        self.assertEqual(re.findall(r', "([a-z_]+)"\)', source.partition("reason = ")[0]), listed)


class CommandLine(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()

    def run_script(self, *args, given=""):
        env = {**os.environ, "HOME": str(self.home), "T3CODE_HOME": str(self.home / "t3")}
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *args], input=given, capture_output=True, text=True,
                              env=env, timeout=30)

    def test_the_commands(self):
        listed = [code(name)[0].split()[0] for name, _outcomes in rows(REFERENCE, "Command")]
        offered = re.search(r"\{([a-z,-]+)\}", self.run_script("--help").stdout)[1].split(",")
        self.assertEqual(set(offered) - {"serve"}, set(listed))

    def test_the_outcomes_and_exits_without_a_service(self):
        table = {code(name)[0].split()[0]: outcomes for name, outcomes in rows(REFERENCE, "Command")}
        given = json.dumps(example("projectPages"))
        for args, text, outcome in ((("status",), "", "not_running"), (("stop",), "", "not_running"),
                                    (("capability",), "", "capability"), (("register-context",), given, "not_running"),
                                    (("settle-preview", "--repo", str(self.home), "--group", "G1", "--task", "T1"), "",
                                     "unavailable")):
            with self.subTest(args[0]):
                done = self.run_script(*args, given=text)
                self.assertEqual(json.loads(done.stdout)["outcome"], outcome)
                self.assertEqual(done.returncode, int(f"`{outcome}`*" in table[args[0]]), done.stderr)
                self.assertEqual(done.stdout.count("\n"), 1)
        self.assertEqual(list(self.home.rglob("native-bridge/*")), [])

    def test_a_skill_keeps_its_panel_for_a_skipped_checkout(self):
        for name in ("t3-autonomous-mode", "t3-retry", "t3-model-settings"):
            text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            route, = (line for line in text.splitlines() if "register-context" in line)
            with self.subTest(name):
                self.assertIn("Only on `registered` with an empty `skipped`", route)
                self.assertIn("if the checkout was skipped", route)

    def test_a_usage_error_is_one_line(self):
        for args, text in (((), ""), (("start", "--dev-origin", "http://x/path"), ""), (("register-context",), "[]"),
                           (("register-context",), '{"version": 1, "other": 1}')):
            with self.subTest(args=args, text=text):
                done = self.run_script(*args, given=text)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertRegex(done.stderr, r"\At3-native-bridge: [^\n]+\n\Z")


class Examples(unittest.TestCase):
    def test_every_example_is_used_here(self):
        self.assertEqual(len(examples()), 4)

    def test_the_envelope(self):
        given = example("status", "nextCursor")
        self.assertEqual(envelope(SERVICE, "ok", data={}, revision="sample-revision"), given)

    def test_the_action(self):
        body = example("action")
        call = router.parse_action(SERVICE, "retry", router.decode_body(json.dumps(body).encode()))
        self.assertEqual((call.action, call.operation, call.expected, call.target, call.params), tuple(
            body[name] for name in ("action", "operationId", "expected", "target", "params")))

    def test_the_context(self):
        body = example("projectPages")
        self.assertEqual(control.parse(json.dumps({"op": "context.register", **body}).encode())["threads"],
                         body["threads"])
        self.assertEqual(contexts.Contexts.parse(body), [
            ("P1", None, "Sample", "/sample/repo"), ("P1", "sample-thread", None, "/sample/repo")])

    def test_the_capability(self):
        with tempfile.TemporaryDirectory() as home, patch.object(capability, "runtime", lambda _home: "0.1.17"), \
                patch.dict(os.environ, T3CODE_HOME=home):
            self.assertEqual(capability.detect(), example("mode"))


class Messages(unittest.TestCase):
    """Every message of section 9.1, made by the route from a hub state that holds the sample values."""

    def setUp(self):
        self.lines = re.search(r"```text\n(Kerrigan .*?)\n```", REFERENCE, re.S)[1].splitlines()
        self.lease = SimpleNamespace(confirmations={})
        self.service = SimpleNamespace(instance="sample-instance", contexts=SimpleNamespace(
            checkout=lambda _name: SimpleNamespace(projects=[{"projectId": "P1"}])))

    def state(self, generation=0, rev=1, strict=False, **request):
        item = {"number": 12, "rev": rev, "state": store.OPEN, "strict": strict, "sourceId": "sample",
                "envelope": {"kind": "milestone", "summary": "Sample", "options": ["One", "Two"]}, "listed": True,
                "createdAt": 1, "source": {"repository": "/sample/.git", "project": "P1", "groupId": "G1", "link": "",
                                           "targetRef": "refs/heads/main", "stream": None, "lead": "sample-lead"}}
        asked = {"number": 13, "rev": 1, "state": store.CHOOSING, "prompt": "Which one?", "offers": [],
                 "outcome": "many", **request}
        return {"generation": generation, store.ITEMS: [item], store.REQUESTS: [asked], store.REPLIES: [],
                "registry": {"status": store.ACTIVE, "epoch": 1, "threadId": "sample-thread", "link": "sample-link"}}

    def say(self, action, state, target=None, params=None, expected=None):
        body = {"version": 1, "instanceId": "sample-instance", "action": action, "target": target or {},
                "params": params or {}, **({"expected": expected} if expected else {})}
        with patch.object(hub, "_load", lambda: (state, {})):
            if state[store.ITEMS][0]["strict"] and action == "reply.instruction":
                call = router.parse_action(self.service, "hub", {**body, "action": "reply.prepare"})
                body["confirmation"] = operations.confirm(self.lease, call, *hub.prepare(self.service, call)[::2])["id"]
            data = hub.instruct(self.service, self.lease, router.parse_action(self.service, "hub", body))
        self.assertEqual(data["instruction"]["kind"], "compose")
        return data["instruction"]["text"]

    def test_the_messages(self):
        strict = self.state(rev=2, strict=True)
        item, asked = ({"item": "12:1"}, "12:1"), ({"request": "13:1"}, "13:1")
        second, branch = ({"item": "12:2"}, "12:2"), {"branch": "release/2.0"}
        made = [
            self.say("reply.instruction", self.state(), item[0], {"option": 2}, item[1]),
            self.say("reply.instruction", self.state(), item[0], {"text": "Keep the existing schedule."}, item[1]),
            self.say("reply.instruction", strict, second[0], {"option": 1}, second[1]),
            self.say("reply.instruction", strict, second[0], {"text": "Merge after the backup."}, second[1]),
            self.say("show.instruction", strict, second[0], {}, second[1]),
            self.say("request.instruction", self.state(), {"checkoutId": "sample", "projectId": "P1"},
                     {"text": "Review the onboarding flow."}),
            self.say("request.instruction", self.state(), {}, {"text": "Review the onboarding flow."}),
            self.say("continue.instruction", self.state(offers=[{"text": "A"}, {"text": "B"}]), asked[0],
                     {"choose": 2}, asked[1]),
            self.say("continue.instruction", self.state(), asked[0], branch, asked[1]),
            self.say("continue.instruction", self.state(), asked[0], {**branch, "stream": "billing"}, asked[1]),
            self.say("continue.instruction", self.state(prompt=None), asked[0], {}, asked[1])]
        self.assertEqual(made, self.lines)

    def test_a_label_after_a_recovery(self):
        said = self.say("show.instruction", self.state(generation=1), {"item": "1-12:1"}, {}, "1-12:1")
        self.assertIn("Show #1-12 r1 [1-12:1, epoch 1-1] in full", said)
        self.assertEqual(said, self.say("show.instruction", self.state(generation=1), {"item": "#1-12"}, {}, "1-12:1"))
        said = self.say("continue.instruction", self.state(generation=1), {"request": "#1-13"},
                        {"branch": "main"}, "1-13:1")
        self.assertIn("Kerrigan #1-13 r1 [1-13:1, epoch 1-1]", said)

    def test_the_other_fixed_messages_are_in_the_code(self):
        # Their values come from group and retry records, which the unit tests build.
        for name, text in (("project_groups", "I confirm post-merge task.settle for group "),
                           ("retry_adapter", "Dispatch its pending candidates only.")):
            self.assertIn(text, REFERENCE)
            self.assertIn(text, (ROOT / f"nativebridge/{name}.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
