"""Exercise local CR and Tri-Plan renderers using synthetic inputs only."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
PLUGINS = HERE.parents[1]
REVISION = "fbc2247822f9ed5b7a8811a76959c7daa67a369c"
DEFECT = dict(summary="Empty input", verdict="findings", findings=[
    dict(severity="P2", reopens="", title="Missing label", location="view.txt:1",
         pattern="Empty title", still_wrong="", instances=["view.txt:1"],
         fix="Use an explicit empty label.", prevent="Add an empty title test.")],
    step_back=[], out_of_scope=[])
CLEAN = dict(summary="Verified", verdict="clean", findings=[], step_back=[], out_of_scope=[])


def synthesis(baseline=True):
    # The renderer ends its final section with a blank line before the attribution appendix.
    name = "synthesis.md" if baseline else "synthesis-en.md"
    return (HERE / name).read_text(encoding="utf-8") + "\n"


def original(path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.check_output(["git", "show", REVISION + ":plugins/" + path],
                                   cwd=HERE, encoding="utf-8", env=env, timeout=15)


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def review_rounds(baseline):
    """One independent temporary repo, one real prompt per mode, never a remote."""
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        repo = home / "demo"
        repo.mkdir()
        env = dict(PATH=os.environ["PATH"], HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_DATE="2025-01-01T12:00:00Z", GIT_COMMITTER_DATE="2025-01-01T12:00:00Z")
        scripts = PLUGINS / "t3-cr-loop/scripts"
        if baseline:
            scripts = home / "scripts"
            scripts.mkdir()
            for name in ("t3-cr-state.sh", "cr-tx.sh", "review-rules.sh", "parse-review.pl"):
                (scripts / name).write_text(original("t3-cr-loop/scripts/" + name))

        def run(*args):
            return subprocess.check_output(args, env=env, cwd=repo, text=True, timeout=30)

        def cr(*args):
            return run("bash", scripts / "t3-cr-state.sh", *args)

        def field(text, key):
            return next(line.split("=", 1)[1] for line in text.splitlines() if line.startswith(key + "="))

        def normalize(text):
            # Digests and run IDs are fixed width. Account for consistent sample install paths.
            return text.replace(str(scripts), "/plugins/t3-cr-loop/scripts").replace(str(home), "/fixture")

        run("git", "init", "-q", "-b", "main")
        run("git", "config", "user.email", "demo@example.invalid")
        run("git", "config", "user.name", "Example")
        (repo / "view.txt").write_text("title\n")
        run("git", "add", "view.txt")
        run("git", "commit", "-qm", "base")
        run("git", "switch", "-qc", "feat/demo")
        (repo / "view.txt").write_text("title=\n")
        run("git", "commit", "-qam", "feature")
        cr("init")
        rounds = []
        for purpose, mode, result in [("initial-full", "full", DEFECT),
                                      ("incremental", "incremental", CLEAN),
                                      ("confirmation-full", "full", CLEAN)]:
            extra = ["--since", since] if mode == "incremental" else []
            info = cr("prepare", "--purpose", purpose, "--mode", mode, "--base", "main",
                      "--slots", "s1", "--owner", "parent", *extra)
            folder = Path(field(info, "ROUND_DIR"))
            slot = [folder, "--slot", "s1", "--attempt", "1", "--owner", "parent"]
            req = field(cr("claim-slot", *slot, "--provider", "codex", "--model", "demo"),
                        "CLIENT_REQUEST_ID")
            prompt = normalize((folder / "prompt.md").read_text())
            if baseline:
                card = prompt
                context = normalize((folder.parents[1] / "ledger.md").read_text())
            else:
                tool = scripts / "t3-cr-context.pl"
                card = normalize(run("perl", tool, "card", folder, "parent", req))
                context = normalize(run("perl", tool, "read", req, card.split()[-1]))
            rounds.append((card, context, result))
            cr("record-dispatch", *slot, "--task-id", "t", "--child-thread-id", "c", "--child-run-id", "r")
            receipt = folder / "input.json"
            receipt.write_text(compact(result))
            cr("record-result", *slot, "--task-id", "t", "--input", receipt)
            cr("finish", folder)
            if result == DEFECT:
                since = run("git", "rev-parse", "HEAD").strip()
                (repo / "view.txt").write_text("title=Empty\n")
                run("git", "commit", "-qam", "fix")
        return rounds


def planning(baseline):
    def ref(name):
        path = "t3-tri-plan/references/" + name
        return original(path) if baseline else (PLUGINS / path).read_text()

    scripts = PLUGINS / "t3-tri-plan/scripts"
    source = scripts / "fixtures/blind-v2.json"
    response = json.loads(source.read_bytes())
    # First attempt. No product fork or prior decision in either dispatch.
    response["product_decisions"] = []
    headings = [line for line in ref("blind-design-prompt.md").splitlines()
                if line.startswith("## ") and (line[3].isdigit() or line == "## Summary")]
    if len(headings) != 12:
        raise ValueError("unexpected candidate format")
    candidates = {}
    for item in response["candidate_set"]:
        slot = item["slot"]
        candidates[slot] = "".join(f"{heading}\n{slot} src/store.py:12\n" for heading in headings)
        item["sha256"] = sha256(candidates[slot].encode()).hexdigest()
    pins = {item["slot"]: item["sha256"] for item in response["candidate_set"]}
    report = synthesis(baseline)
    if baseline:
        del response["schema_version"]
        response["synthesis_body_markdown"] = report
    else:
        with TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "manifest.json"
            manifest.write_text(compact(pins))
            source = Path(tmp) / "reply.json"
            source.write_text(compact(response))
            output = Path(tmp) / "judge.json"
            subprocess.check_output(["perl", scripts / "validate-blind-eval.pl", "--input", source,
                                     "--candidates-manifest", manifest, "--write-canonical", output],
                                    timeout=15)
            if json.loads(output.read_bytes())["synthesis_body_markdown"] != report:
                raise ValueError("fixture synthesis changed, check both arms")
    task = ".trellis/tasks/demo"
    prd = f"{task}/prd.md " + "f" * 64 + "\n"
    paths = "".join(f"{task}/research/plans/candidates/{k}.md {v}\n" for k, v in pins.items())
    design = ref("blind-design-prompt.md").replace("<TASK>", task)
    judge = ref("blind-judge-prompt.md" if baseline else "blind-judge-v2-prompt.md")
    review = ref("design-review-prompt.md")
    for tag, value in {"TASK": task, "FROZEN_LEDGER_PATH": task + "/ledger.md",
                       "REVIEWED_DESIGN_SNAPSHOT": task + "/snapshot.md",
                       "REVIEWED_DESIGN_SHA256": "e" * 64, "BASE_SHA": "a" * 40}.items():
        review = review.replace("<" + tag + ">", value)
    if baseline:
        designer_header, judge_header = prd, prd + paths
    else:
        header = dict(prd=task + "/prd.md", sha256="f" * 64)
        designer_header = compact(header) + "\n"
        judge_header = compact(dict(header, candidate_dir=task + "/research/plans/candidates",
                                    candidate_set=response["candidate_set"])) + "\n"
    return [
        ("designer", 3, designer_header + design, None, list(candidates.values())),
        ("judge", 1, judge_header + judge.replace("<TASK>", task),
         ref("blind-eval.schema.json") if baseline else None, response),
        ("reviewer", 3, prd + paths + review, ref("design-review-output.schema.json"),
         dict(CLEAN, mode="full", reviewed_design_sha256="e" * 64, verified=[])),
    ]
