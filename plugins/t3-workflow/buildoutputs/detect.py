"""Find the output folders that a command names. It reads only text, starts nothing and expands nothing."""
from dataclasses import dataclass
import os
import re

from . import paths

KEYWORDS = ("xcodebuild", "-derivedDataPath", "--build-path", "--scratch-path", "--output-dir")
PATH_FLAGS = KEYWORDS[1:]
DERIVED_DATA, SWIFT_BUILD = "derived-data", "swift-build"
_WRAPPER = "t3-test-gate.py"
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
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


# ---- shell text ----
def words(text):
    """(value, is literal) of each word, without redirections and comments.

    A word is literal if the shell passes exactly this value. Everything that a shell could expand makes it not
    literal: `~` at the start or after `=`, `$` and backticks outside single quotes, and unquoted glob, brace and
    history characters.
    """
    found, value, literal, quote, started = [], [], True, None, False
    is_target = False       # the next word belongs to a redirection
    index, size = 0, len(text)

    def end():
        nonlocal value, literal, started, is_target
        if started:
            if not is_target:
                found.append(("".join(value), literal))
            is_target = False
        value, literal, started = [], True, False

    while index < size:
        char = text[index]
        index += 1
        if quote == "'":
            if char == "'":
                quote = None
            else:
                value.append(char)
            continue
        if char == "\\" and index < size:
            following = text[index]
            index += 1
            if following == "\n":
                continue
            started = True
            if following in "$`":
                literal = False
            if quote and following not in '$`"\\':
                value.append(char)
            value.append(following)
            continue
        if char in "$`" or char == "\\":     # Shells differ in what they do with a backslash at the end.
            literal, started = False, True
            value.append(char)
            continue
        if quote:
            if char == quote:
                quote = None
            else:
                value.append(char)
            continue
        if char in "'\"":
            quote, started = char, True
        elif char in " \t\n":
            end()
        elif char == "#" and not started:
            end()
            index = text.find("\n", index)
            if index < 0:
                break
        elif char in "<>":
            if "".join(value).isdigit() or value == ["&"]:
                value, started = [], False
            end()
            while index < size and text[index] in "<>&|":
                index += 1
            is_target = True
        else:
            # A shell separates words only at the characters above, but tools differ in how they treat other whitespace.
            if (char in "*?[]{}!^#()|;&" or char.isspace() or char in "~=" and not value
                    or char == "~" and value[-1] == "="):
                literal = False
            started = True
            value.append(char)
    if quote:
        literal = False
    end()
    return found


_HEREDOC = re.compile(r"""<<(-?)[ \t]*((?:'[^'\n]*'|"[^"\n]*"|\\.|[^\s;&|()<>'"\\])+)""")
_ESCAPED_QUOTE = re.compile(r"\$'(?:[^'\\]|\\.)*?\\'", re.DOTALL)


def is_readable(text):
    """Whether this package reads the quotes of the text as a shell does. It does not know the escapes of `$'...'`."""
    return not _ESCAPED_QUOTE.search(text)


def _heredoc_end(text, index, waiting):
    """The index after the bodies that start here, or None if a body can start commands that have a comment."""
    for delimiter, may_indent, is_quoted in waiting:
        start = index
        while index < len(text):
            end = text.find("\n", index) + 1 or len(text)
            line, index = text[index:end].rstrip("\n"), end
            if (line.lstrip("\t") if may_indent else line).rstrip("\r") == delimiter:
                break
        body = text[start:index]
        if not is_quoted and "#" in body and ("$(" in body or "`" in body):
            return None
    return index


def _arithmetic_end(text, index):
    """The index after `((...))`, or None if it can hold a comment, because it can also be two subshells."""
    depth, start = 0, index
    while index < len(text):
        depth += {"(": 1, ")": -1}.get(text[index], 0)
        index += 1
        if not depth:
            return None if re.search(r"[\s(;&|]#|['\"]", text[start:index]) else index
    return None


def without_comments(text):
    """The text without its shell comments, or None if it has a construct that this reader cannot follow."""
    if "$(" in text and re.search(r"\bcase\s", text):
        return None     # The `)` of a pattern looks like the end of the substitution.
    # `inside` holds what is open: `"`, "`", `}` of a parameter, `)` of a subshell and `$)` of a substitution.
    kept, inside, waiting, started, index = [], [], [], False, 0
    while index < len(text):
        char, where, end = text[index], inside[-1] if inside else "", index + 1
        has_commands = where not in ('"', "}")
        if char == "\\":
            end += 1
            started = started or text[index + 1:end] != "\n"
        elif char == "`":
            if "`" in inside:
                del inside[inside.index("`"):]
                started = True
            else:
                inside.append("`")
                started = False
        elif text.startswith("$((", index) or has_commands and not started and text.startswith("((", index):
            end = _arithmetic_end(text, index + (char == "$"))
            started = True
        elif text.startswith(("$(", "${"), index):
            end += 1
            inside.append("}" if text[index + 1] == "{" else "$)")
            started = False
        elif where == '"':
            if char == '"':
                inside.pop()
                started = True
        elif char == '"':
            inside.append(char)
        elif char == "'" and (has_commands or '"' not in inside):
            end = text.find("'", end) + 1 or None
            started = True
        elif where == "}":
            if char == "}":
                inside.pop()
                started = True
        elif char == "#" and not started:
            if "[[" in text and text[index - 1:index] in ("(", "|"):
                return None     # It can belong to a pattern.
            ends = [text.find(mark, index) for mark in ("\n", "`")[:1 + ("`" in inside)]]
            index = min((found for found in ends if found >= 0), default=len(text))
            continue
        elif char == "(":
            inside.append("$)" if text[index - 1:index] in ("<", ">") else ")")
            started = False
        elif char == ")":
            started = where == "$)"
            if where in (")", "$)"):
                inside.pop()
        elif text.startswith("<<<", index):
            end += 2
            started = False
        elif text.startswith("<<", index):
            found = _HEREDOC.match(text, index)
            end = found and found.end()
            if found:
                waiting.append((re.sub(r"['\"\\]", "", found[2]), found[1], bool(re.search(r"['\"\\]", found[2]))))
            started = True
        elif char == "\n" and waiting:
            end, waiting, started = _heredoc_end(text, end, waiting), [], False
        else:
            started = char not in " \t\n;&|<>"
        if end is None:
            return None
        kept.append(text[index:end])
        index = end
    return None if inside else "".join(kept)


def is_literal(text, value):
    """Whether each word with this value is literal, and there is one."""
    found = [literal for word, literal in words(text) if word == value]
    return bool(found) and all(found)


# ---- commands ----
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
    if name in _SHELLS or _INTERPRETERS.fullmatch(name):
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


def observe(tokens, arguments, cwd, runners=()):
    """The builds of one simple command.

    `tokens` are its words without wrappers. `arguments` are the words of its text as (value, is literal), or None if
    an outer layer is not proven. `cwd` is its working directory, or None if several ones are possible.
    """
    if not tokens:
        return []
    is_proven, arguments = arguments is not None, arguments or []
    start = next((index for index, (word, _literal) in enumerate(arguments) if word == tokens[0]), 0)
    arguments = arguments[start:]
    end = next((index for index, (word, _literal) in enumerate(arguments) if word == "--"), None)
    found = _tool(tokens, arguments[:end], runners)
    if not found:
        return []
    tool, kind, flags, fields = found
    arguments, seen = arguments[:end], []
    for flag in flags:
        values = _values(arguments, flag)
        if not values and any(word == flag or word.startswith(flag + "=") for word in tokens):
            values = [(None, False)]
        if len(set(values)) > 1:
            values = [(None, False)]    # Which one counts depends on the tool.
        for value, literal in values[:1]:
            path, problem = None, None
            if not (is_proven and literal and value):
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
