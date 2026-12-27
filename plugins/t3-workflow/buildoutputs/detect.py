"""Find the output folders that a command names. It reads only text, starts nothing and expands nothing."""
from dataclasses import dataclass
import os
import re

from . import paths

KEYWORDS = ("xcodebuild", "-derivedDataPath", "--build-path", "--scratch-path", "--output-dir")
PATH_FLAGS = KEYWORDS[1:]
DERIVED_DATA, SWIFT_BUILD = "derived-data", "swift-build"
_WRAPPER = "t3-test-gate.py"
SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
_INTERPRETERS = re.compile(r"python[\d.]*|node|bun|deno|ruby|perl")
_SCRIPT = re.compile(r"build|test", re.IGNORECASE)
_SWIFT_INFO = ("--help", "-h", "--version", "--show-bin-path")
_DIRECTORY_FLAGS = ("--package-path", "--chdir", "--directory", "--dir", "--cwd", "--prefix")
# Only calls that build nothing. An option that a real build can have does not belong here.
_XCODE_INFO = ("-help", "--help", "-h", "-version", "--version", "-list", "-license", "-usage", "-showsdks",
               "-showdestinations", "-showBuildSettings", "-showBuildSettingsForIndex",
               "-showTestPlans", "-showComponent", "-checkFirstLaunchStatus", "-runFirstLaunch", "-downloadPlatform",
               "-downloadAllPlatforms", "-downloadComponent", "-importPlatform", "-importComponent", "-exportArchive",
               "-exportNotarizedApp", "-create-xcframework", "-find-executable", "-find-library")
_XCODE_ACTIONS = ("build", "build-for-testing", "analyze", "archive", "test", "test-without-building", "docbuild",
                  "installsrc", "install")


@dataclass(frozen=True)
class Observation:
    """One build. Without a flag, `flag` is None. `path` is None if the value cannot be proven."""
    tool: str
    kind: str
    flag: object = None
    path: object = None
    problem: object = None      # "literal" or "directory"
    platform: object = None
    role: object = None


def may_build(command):
    return any(word in command for word in KEYWORDS)


def _values(arguments, flag):
    """[(value, is literal)] of a flag. Only a flag with two dashes takes the form with `=`."""
    found = []
    for index, (word, literal) in enumerate(arguments):
        if word == flag:
            found.append(arguments[index + 1] if literal and index + 1 < len(arguments) else (None, False))
        elif flag.startswith("--") and word.startswith(flag + "="):
            found.append((word[len(flag) + 1:], literal))
    return found


def _script(tokens, runners):
    """Whether the command starts a build or test script, or a runner of the project policy."""
    name, position = os.path.basename(tokens[0]), 0
    if name in SHELLS or _INTERPRETERS.fullmatch(name):
        position = next((index for index, word in enumerate(tokens) if index and not word.startswith("-")), 0)
        if any(word in ("-c", "-m", "-e") for word in tokens[1:position or None]):
            return False
        name = os.path.basename(tokens[position]) if position else ""
    if name == _WRAPPER:
        return False
    text = " ".join(tokens)
    if any(re.search(runner["commandPattern"], text) for runner in runners):
        return True
    is_file = position > 0 or "/" in tokens[0] or "." in name
    return bool(name) and is_file and bool(_SCRIPT.search(name))


def _xcode(tokens, arguments):
    names = [word for word, _literal in arguments]
    given = names + tokens[1:]
    if any(word in _XCODE_INFO for word in given):
        return None
    if not any(word in _XCODE_ACTIONS for word in given) and "clean" in given:
        return None
    destinations, sdks = ([value if literal else None for value, literal in _values(arguments, flag)]
                          for flag in ("-destination", "-sdk"))
    if "-destination" in tokens and not destinations or "-sdk" in tokens and not sdks:
        return {"platform": None}
    return {"platform": paths.xcode_platform(destinations, sdks)}


def _tool(tokens, arguments, runners):
    """(tool, kind, flags, key fields) of a build, or None."""
    name = os.path.basename(tokens[0])
    if name == "xcodebuild":
        fields = _xcode(tokens, arguments)
        return fields and (name, "derived-data", PATH_FLAGS[:1], {**fields, "role": DERIVED_DATA})
    if name == "swift":
        if tokens[1:2] not in (["build"], ["test"]) or any(word in _SWIFT_INFO for word in tokens):
            return None
        return name, "other", PATH_FLAGS[1:3], {"platform": paths.swift_platform(), "role": SWIFT_BUILD}
    if _script(tokens, runners):
        return "script", "test-output", PATH_FLAGS, {}
    return None


def observe(words, cwd, runners=()):
    """The builds of one simple command without its wrappers. `words` are its (value, is literal), and `cwd` is its
    directory, or None if it is not proven."""
    if not words:
        return []
    tokens = [word for word, _literal in words]
    arguments = words[:tokens.index("--") if "--" in tokens else None]
    found = _tool(tokens, arguments, runners)
    if not found:
        return []
    tool, kind, flags, fields = found
    seen = []
    for flag in flags:
        values = _values(arguments, flag)
        if len(set(values)) > 1:
            values = [(None, False)]    # Which one counts depends on the tool.
        for value, literal in values[:1]:
            path, problem = None, None
            if not (literal and value):
                problem = "literal"
            elif os.path.isabs(value):
                path = paths.canonical(value)
            elif cwd is None or tool != "xcodebuild" and any(
                    word.partition("=")[0] in _DIRECTORY_FLAGS or word.startswith("-C") for word in tokens):
                problem = "directory"
            else:
                path = paths.canonical(value, str(cwd))
            seen.append(Observation(tool, kind, flag, path, problem, **fields))
    if not seen and tool == "xcodebuild":
        seen.append(Observation(tool, kind, **fields))
    return seen
