"""Project panel choices into the native plan / CR config-show engines.

Keep repository values in the repository layer. Converting them to user config
or --override-* would mark unapproved providers as explicitly trusted.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile


FIELDS = {
    "plan": {
        "DESIGNERS": "designers", "JUDGE": "judge",
        "PLAN_REVIEWER": "defaultReviewer", "PLAN_COUNCIL": "reviewCouncil",
    },
    "cr": {"CR_REVIEWER": "defaultReviewer", "CR_COUNCIL": "council"},
}


def _spec(value):
    return {
        "providerInstanceId": value["provider"], "model": value["model"],
        "effort": value["effort"], "effortKey": value["effortKey"],
    }


def _apply(kind, roles, user, project):
    # The judge inherits the original config default. Editing just the Phase 3
    # reviewer must not retarget the judge or promote an inherited repo value.
    if (kind == "plan" and "PLAN_REVIEWER" in roles and "JUDGE" not in roles
            and "judge" not in user and "judge" not in project):
        owner = project if "defaultReviewer" in project else user
        owner["judge"] = owner["defaultReviewer"]
    for role, field in FIELDS[kind].items():
        if role not in roles:
            continue
        project.pop(field, None)
        if field in ("designers", "reviewCouncil", "council"):
            members = "reviewers" if field == "council" else "members"
            user[field] = {"effortMode": "per-model", members: [_spec(v) for v in roles[role]]}
        else:
            user[field] = _spec(roles[role])


def _arguments(kind, args):
    """Keep path arguments valid when CR needs an isolated working directory."""
    probe = ["--allow-non-tri"] if kind == "plan" else []
    final = []
    rest = iter(args)
    for flag in rest:
        final.append(flag)
        if flag in ("--ignore-project-config", "--use-project-config"):
            probe.append(flag)
        elif flag != "--allow-non-tri":
            value = next(rest, None)
            if value is None:
                break  # Leave missing values for the state engine to diagnose.
            if flag in ("--task", "--capabilities") and value:
                value = os.path.abspath(value)
            final.append(value)
            if flag == "--task":
                probe.extend((flag, value))
    return probe, final


def _environment():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def repo_root(repo):
    """Honor the selected worktree, even if launched from another Git project."""
    path = Path(repo).expanduser().resolve()
    if not path.is_dir():
        return path
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path,
                            env=_environment(), capture_output=True, text=True, timeout=5)
    return path if result.returncode else Path(result.stdout.rstrip("\n")).resolve()


def _invoke(kind, script, directory, options, env=None):
    command = ["bash", str(Path(script).resolve(strict=True)), "config-show"]
    if kind == "plan":
        command += ["--repo", str(directory)]
    return subprocess.run(command + options, cwd=directory, env=env or _environment(),
                          stdout=subprocess.PIPE, encoding="utf-8", timeout=30)


def project_ignored(kind, script, repo, args):
    """Ask the native engine, including any ignore decision persisted on resume."""
    probe, _ = _arguments(kind, args)
    result = _invoke(kind, script, repo_root(repo), probe)
    return "PROJECT_CONFIG_IGNORED=1" in result.stdout.splitlines()


def resolve(kind, script, repo, roles, args):
    """Run native config-show and return its completed process without writing user files."""
    repo = repo_root(repo)
    probe, final = _arguments(kind, args)

    if not roles.keys() & FIELDS[kind].keys():
        return _invoke(kind, script, repo, final)

    # Validate both original documents before parsing/rewriting any keys.
    # Defer live model validation until overrides have replaced old targets.
    original = _invoke(kind, script, repo, probe)
    if original.returncode or not original.stdout.startswith("CONFIGURED=1\n"):
        return original
    plan = kind == "plan"
    plugin = "t3-tri-plan" if plan else "t3-cr-loop"
    variable = "T3_TRI_PLAN_CONFIG" if plan else "T3_CR_LOOP_CONFIG"
    user_path = Path(os.getenv(variable) or (Path.home() / ".config" / plugin / "config.json"))
    project_path = repo / f".{plugin}.json"
    user = json.loads((repo / user_path).read_text(encoding="utf-8"))
    has_project = f"PROJECT_CONFIG={project_path}\n" in original.stdout
    project = json.loads(project_path.read_text(encoding="utf-8")) if has_project else {}
    _apply(kind, roles, user, project)

    # Supplying complete model objects avoids --override-model's fallback to
    # the old reviewer's effort, which is invalid for models without that knob.
    with tempfile.TemporaryDirectory(prefix="t3-models-") as directory:
        temp = Path(directory).resolve()
        config = temp / "user.json"
        config.write_text(json.dumps(user), encoding="utf-8")
        env = dict(_environment(), **{variable: str(config)})
        cwd = repo
        if has_project:
            cwd = temp
            (temp / project_path.name).write_text(json.dumps(project), encoding="utf-8")
            if not plan:
                # CR finds its project config via git, retaining the original
                # branch's persisted ignore-project decision in the common dir.
                git_dir = subprocess.check_output(
                    ["git", "rev-parse", "--absolute-git-dir"], cwd=repo, env=env, text=True, timeout=10)
                env.update(GIT_DIR=git_dir.rstrip("\n"), GIT_WORK_TREE=str(temp))
        result = _invoke(kind, script, cwd, final, env)
        result.stdout = result.stdout.replace(f"USER_CONFIG={config}\n", f"USER_CONFIG={user_path}\n")
        result.stdout = result.stdout.replace(f"PROJECT_CONFIG={temp / project_path.name}\n",
                                              f"PROJECT_CONFIG={project_path}\n")
        return result
