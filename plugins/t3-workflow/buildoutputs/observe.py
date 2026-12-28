"""Register the output folders of an allowed command and say what the caller should do differently."""
import os
import shlex
import time

from communication.contracts import ROOT

from . import detect, paths, register

PREFIX = "[T3_BUILD_OUTPUT]"
MAX_MESSAGES = 5
_UNCERTAIN = ("The command cannot be read with certainty, so no folder is registered for its build. "
              "Run the build as a command of its own.")
_LATE = "For at least one build, no time was left to register its folder. The next build tries again."


def _command(seen):
    """The build-root command that prints a folder for this build."""
    script = shlex.quote(str(ROOT / "scripts/t3-flow.py"))
    kind = "" if seen.kind == "derived-data" else f" --kind {seen.kind}"
    return f"python3 -B {script} build-root --platform {seen.platform or 'PLATFORM'} --role {seen.role or 'ROLE'}{kind}"


def _task(segment):
    """The one task of a segment, or None. Several possible directories can belong to several tasks."""
    found = [register.output_context(context, cwd) for context, cwd in zip(segment["contexts"], segment["cwds"])]
    places = {context and (str(context["stateFile"]), register.delegate_of(context)) for context in found}
    return found[0] if len(places) == 1 else None


class _Task:
    """The builds of one command in one task."""

    def __init__(self, context, seconds):
        self.writer = register.Writer(context, seconds, register.HOOK_LOCK_SECONDS)
        self.delegate = register.delegate_of(context)

    def _missing_flag(self, seen, key):
        text = "xcodebuild runs without -derivedDataPath, so it fills the shared DerivedData folder of Xcode."
        try:
            folder = key and register.reusable_folder(self.writer.state, key)
            if key and not folder:
                self.writer.root()
                folder = register.folder_for(self.writer.state, key)
                if paths.row_at(self.writer.state, paths.canonical(folder)):
                    folder = None   # It is finished. The command says what to do.
        except (ValueError, OSError):
            folder = None
        if folder:
            return f"{text} Use -derivedDataPath {shlex.quote(folder)}"
        return f"{text} Get a folder with: {_command(seen)}"

    def _is_cache(self, path):
        root, status = paths.root_status(self.writer.state, self.writer.git_dir)
        return status == paths.PROVEN and paths.inside(path, os.path.realpath(root))

    def _register(self, seen, key):
        state, path = self.writer.state, seen.path
        root = paths.managed_root(state)
        if (root and path == os.path.realpath(root) or paths.is_protected(path, state)
                or paths.has_tracked_files(path, self.writer.deadline - time.monotonic())):
            if time.monotonic() >= self.writer.deadline:
                return _LATE    # Git had no time to answer.
            return (f"{path} is not registered, because it is a shared or protected folder or contains tracked files. "
                    f"Use an own folder, for example from: {_command(seen)}")
        try:
            self.writer.add(path, seen.kind, key, cache=seen.tool != "script" and self._is_cache(path))
        except (ValueError, OSError) as exc:
            return f"{path} could not be registered: {exc}. The next build tries again."
        return None

    def messages(self, seen):
        key = paths.output_key(seen.platform, seen.role, self.delegate) if seen.role else None
        if seen.flag is None:
            return [self._missing_flag(seen, key)]
        if seen.path is None:
            what = ("is relative to a directory that is not certain" if seen.problem == "directory" else
                    "is not one literal path")
            return [f"The value of {seen.flag} {what}, so the folder is not registered. "
                    f"Write the absolute path literally, for example the one from: {_command(seen)}"]
        found = []
        first = key and register.reusable_folder(self.writer.state, key)
        if first and paths.canonical(first) != seen.path:
            found.append(f"{first} is already registered for {key[0]} {key[1]}. Use it instead of a second folder "
                         f"({seen.path}).")
        row = paths.row_at(self.writer.state, seen.path)
        if row is None:
            found.append(self._register(seen, key))
            row = paths.row_at(self.writer.state, seen.path)    # Another process can have been faster.
        if row and row["disposition"] == "cleaned":
            found.append(f"{seen.path} is registered as cleaned. If this build fills it again, run upsert-build-output "
                         "with the disposition active and --reopen.")
        return [text for text in found if text]


def record(segments):
    """Register what `evaluate_command` found under `buildSegments`. Returns one combined warning or None."""
    end = time.monotonic() + register.HOOK_SECONDS
    tasks, found = {}, []
    for segment in segments:
        if time.monotonic() >= end:
            found.insert(0, _LATE)
            break
        words, policy = segment["words"], (segment["contexts"][0] or {}).get("policy") or {}
        builds = detect.observe(words, segment["directory"], policy.get("customRunners", ()))
        if not segment["isCertain"]:
            if (builds or not words) and any(map(register.output_context, segment["contexts"], segment["cwds"])):
                found.append(_UNCERTAIN)
            continue
        context = _task(segment) if builds else None
        if context is None:
            continue
        name = str(context["stateFile"]), register.delegate_of(context)
        if name not in tasks:
            tasks[name] = _Task(context, max(0, end - time.monotonic()))
        for seen in builds:
            found.extend(tasks[name].messages(seen))
    found = list(dict.fromkeys(found))[:MAX_MESSAGES]
    return " ".join([PREFIX, *found]) if found else None
