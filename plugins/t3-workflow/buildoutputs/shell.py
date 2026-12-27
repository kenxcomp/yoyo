"""Read the commands that a shell text certainly runs, with their words and their directory.

The test gate has its own reader, which must find everything that might run. This one is for the build output observer
and works the other way round: it knows a small part of the shell language, and everything else makes the whole text
unreadable. It starts nothing and expands nothing.
"""
from dataclasses import dataclass, replace
import os
import re
from typing import NamedTuple

from .detect import PATH_FLAGS, SHELLS

# Each opening keyword with the one that ends its block, and what is allowed in between.
_BLOCKS = {"if": "fi", "for": "done", "while": "done", "until": "done", "{": "}"}
_PARTS = {"then": "fi", "elif": "fi", "else": "fi", "do": "done"}
_KEYWORDS = {*_BLOCKS, *_BLOCKS.values(), *_PARTS, "!"}
_UNREADABLE = {"case", "esac", "function", "coproc", "select", "repeat", "foreach"}
# After these commands or a use of these names, later words can mean something else.
_CHANGERS = {"eval", "source", ".", "trap", "alias", "shopt", "setopt", "unsetopt", "emulate", "autoload", "enable",
             "disable", "hash", "builtin", "noglob", "nocorrect"}
_SPECIAL_NAMES = re.compile(r"cdpath|bash_env|zdotdir|shellopts|bashopts", re.IGNORECASE)
# The arguments with which these commands change only variables and what happens after an error.
_SET = re.compile(r"[-+][euxo]+|pipefail|errexit|nounset|xtrace")
_HARMLESS = {"set": _SET, **dict.fromkeys(("export", "declare", "typeset", "readonly", "local"),
                                          re.compile(r"[-+][^f]*|\w+(\+?=.*)?", re.DOTALL))}
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
_ELEMENT = re.compile(r"\w+\[")      # In zsh, it can also belong to the table of the functions or aliases.
_ARRAY = re.compile(r"\([\w\s./-]*\)")
# After `$`: arithmetic, a parameter and text without an escape, all without quotes and nested expansions. An error in
# the arithmetic, such as two names without an operator, would end the shell.
_EXPANSION = re.compile(r"""\(\((?![^)]*\w\s+\w)[^'"`$()\\]*\w\s*\)\)|\{[^\s|'"`$\\{}][^'"`$\\{}]*\}|'[^'\\]*'""")
_REDIRECTION = re.compile(r"&>>?|\d*(<<<|<<-?|<>|<&|>>|>&|>\||<|>)")
_DELIMITER = re.compile(r"""[ \t]*(?:'([^'\n]+)'|"([^"\n$`\\]+)"|\\([\w.-]+)|([\w.-]+))(?=[\s;&|<>)]|$)""")
_BLANK = re.compile(r"(?:[ \t]|\\\n)*(?:#[^\n]*)?")
_OPERATOR = re.compile(r"&&|\|\||[;&|\n)]|$")
# Not every `sh` knows these forms, and `&>` has another meaning there.
_NOT_IN_SH = re.compile(r"&>|<<<|\w=\(|\[\[")
_SHELL_OPTION = re.compile(r"-[celux]*o?|--login|--norc|--noprofile")
_LOGIN = re.compile(r"-\w*l\w*|--login")
_WITHOUT_STARTUP = {"sh", "dash", "bash"}    # Others, such as zsh, read a file before every text.


class Unreadable(ValueError):
    pass


class Word(NamedTuple):
    value: str
    is_literal: bool    # whether the shell passes exactly this value
    raw: str


class Command(NamedTuple):
    """One simple command without its wrappers. Without words, only its text is known to name an output folder."""
    words: list         # (value, is literal)
    directory: object   # None if it is not proven
    is_certain: bool    # whether a tool with this name gets these words


@dataclass
class _Shell:
    directory: object
    is_changed: bool = False
    has_moved: bool = False     # by a `cd` that is proven only for what follows with `&&` and `|`


_UNKNOWN = Command([], None, False)


def _names_flag(text):
    return any(flag in text for flag in PATH_FLAGS)


def read(text, directory, peel):
    """The commands of a shell text, or of the list of arguments of a process that starts without a shell. `peel` is
    the function that removes wrappers such as `env` and `nohup`."""
    shell = _Shell(directory)
    try:
        if isinstance(text, str):
            reader = _Reader(text, peel)
            reader.list(shell, "")
        else:
            reader = _Reader("", peel)
            reader.run(shell, [Word(word, True, word) for word in text], False)
    except Unreadable:
        return [_UNKNOWN] if _names_flag(text if isinstance(text, str) else " ".join(text)) else []
    return reader.found


def _after_cd(directory, target):
    """The `$PWD` after a `cd` that succeeds, or None if the text does not prove it."""
    # `CDPATH` can lead every other relative name elsewhere.
    is_searched = os.environ.get("CDPATH") and target.split("/")[0] not in ("", ".", "..")
    if target[:1] in ("", "-", "+") or is_searched or directory is None and not os.path.isabs(target):
        return None
    joined = os.path.join(directory or "/", target)
    # After a symlink, `..` leads a shell and the system to different folders.
    return os.path.normpath(joined) if os.path.realpath(joined) == os.path.realpath(os.path.normpath(joined)) else None


class _Reader:
    def __init__(self, text, peel):
        self.text, self.peel, self.index = text, peel, 0
        self.found, self.is_test = [], False

    def take(self, pattern):
        """The match of a pattern at this place. The reader goes on behind it."""
        found = pattern.match(self.text, self.index)
        if not found:
            raise Unreadable
        self.index = found.end()
        return found

    def word(self, shell):
        """The word at this place, which is empty before an operator.

        Everything that a shell could expand makes it not literal: `~` at the start or after `=`, `$` outside single
        quotes, and unquoted glob, brace and history characters.
        """
        text, start, value, is_literal, is_quoted = self.text, self.index, "", True, False
        while self.index < len(text):
            char, following = text[self.index], text[self.index + 1:self.index + 2]
            self.index += 1
            if char == '"':
                is_quoted = not is_quoted
            elif char == "`":
                raise Unreadable
            elif char == "$":
                value, is_literal = value + self.expansion(shell, following, is_quoted), False
            elif char == "\\":      # Shells differ in what they do with one at the end.
                is_literal = is_literal and following not in ("", "$", "`")
                is_kept = not following or is_quoted and following not in '$`"\\\n'
                value += (char if is_kept else "") + (following if following != "\n" else "")
                self.index += len(following)
            elif is_quoted:
                value += char
            elif char == "'":
                end = text.find("'", self.index)
                if end < 0:
                    raise Unreadable
                value, self.index = value + text[self.index:end], end + 1
            elif char in " \t\n;&|<>()":
                self.index -= 1
                if char != "(" or not _ASSIGNMENT.fullmatch(text[start:self.index]):
                    break
                value, is_literal = value + self.take(_ARRAY)[0], False
            else:
                # A shell separates words only at blanks, but tools differ in how they treat other whitespace.
                if (char in "*?[]{}!^#" or char.isspace() or char in "~=" and not value
                        or char == "~" and value[-1] == "="):
                    is_literal = False
                value += char
        if is_quoted:
            raise Unreadable
        return Word(value, is_literal, text[start:self.index])

    def expansion(self, shell, following, is_quoted):
        """The text of what stands behind a `$`. Commands in it run in a copy of the shell."""
        start = self.index
        if following == "(" and not self.text.startswith("((", start):
            self.index += 1
            self.list(replace(shell, has_moved=False), ")")
        elif following in ("(", "{") or following == "'" and not is_quoted:
            self.take(_EXPANSION)
        elif following == "[":
            raise Unreadable
        return self.text[start - 1:self.index]

    def list(self, shell, closing):
        """Read until the closing parenthesis or the end of the text. Returns whether there was a command."""
        blocks, heredocs, before, keyword = [], [], "", None
        start, words, other = self.index, [], ""    # `other` is what a command has besides words
        while True:
            self.take(_BLANK)
            is_start = not words and not other
            if _REDIRECTION.match(self.text, self.index):
                self.redirection(shell, heredocs)
                other = other or "part"
            elif _OPERATOR.match(self.text, self.index):
                operator = self.take(_OPERATOR)[0]
                if operator == "&" and other == "part" and not words:
                    raise Unreadable    # zsh refuses an assignment here.
                if not is_start:
                    can_move = operator == "&&" and before in ("", ";", "\n", "&&") and not keyword
                    self.finish(shell, words, self.text[start:self.index], operator, can_move)
                    before, keyword = operator, None
                elif operator not in ("\n", closing) or operator != "\n" and before in ("&&", "||", "|"):
                    raise Unreadable
                if operator in (")", ""):
                    if operator != closing or heredocs or blocks or self.is_test:
                        raise Unreadable
                    return bool(before)
                if operator == "\n":
                    self.skip_bodies(heredocs)
                start, words, other = self.index, [], ""
            elif self.text[self.index] == "(":
                self.index += 1
                # `((` is arithmetic, and `()` belongs to a function.
                if not is_start or self.text.startswith("(", self.index) or not self.list(
                        replace(shell, has_moved=False), ")"):
                    raise Unreadable
                start, other = self.index, "block"
            else:
                word = self.word(shell)
                is_reserved = not other and all(item.raw in ("time", "-p") for item in words)
                # zsh takes braces for keywords everywhere, and shells differ in where they accept `!`.
                if (other == "block" or is_reserved and word.raw in _UNREADABLE or not words and _ELEMENT.match(word.raw)
                        or not is_start and word.raw in ("{", "}")
                        or word.raw == "!" and (before == "|" or keyword == "!")):
                    raise Unreadable
                if is_reserved and word.raw in _KEYWORDS:
                    self.keyword(word.raw, blocks, is_start)
                    # A block can run several times or never.
                    shell.directory, shell.has_moved, keyword = None, False, word.raw
                    other = "block" if word.raw in _BLOCKS.values() else ""
                    words = [word] if word.raw == "for" else []
                elif not words and _ASSIGNMENT.match(word.raw):
                    other = "part"
                else:
                    words.append(word)

    @staticmethod
    def keyword(name, blocks, is_start):
        if not is_start or name in _KEYWORDS - {*_BLOCKS, "!"} and blocks[-1:] != [_PARTS.get(name, name)]:
            raise Unreadable
        if name in _BLOCKS:
            blocks.append(_BLOCKS[name])
        elif name in _BLOCKS.values():
            blocks.pop()

    def redirection(self, shell, heredocs):
        operator = self.take(_REDIRECTION)[1]
        if operator in ("<<", "<<-"):
            found = self.take(_DELIMITER)
            heredocs.append((found[found.lastindex], operator == "<<-", found.lastindex < 4))
            return
        self.take(_BLANK)
        if not self.word(shell).raw:
            raise Unreadable

    def skip_bodies(self, heredocs):
        for delimiter, may_indent, is_quoted in heredocs:
            last_line = ("^\t*" if may_indent else "^") + re.escape(delimiter) + r"(?:\n|\Z)"
            end = re.compile(last_line, re.MULTILINE).search(self.text, self.index)
            # Without quotes around the delimiter, a shell also runs commands and joins lines in the body.
            if not end or not is_quoted and re.search(r"`|\$[(\[]|\\\n", self.text[self.index:end.start()]):
                raise Unreadable
            self.index = end.end()
        heredocs.clear()

    # ---- commands ----
    def finish(self, shell, words, text, operator, can_move):
        """Report a command and apply what it does to its shell."""
        if _SPECIAL_NAMES.search(text):
            shell.directory, shell.is_changed = None, True
        if words and words[0].raw == "for":
            if len(words) < 2 or len(words) > 2 and words[2].raw != "in":
                raise Unreadable
        elif words and (self.is_test or words[0].raw == "[["):
            self.is_test = words[-1].raw != "]]"    # `&&` and `||` in it look like the end of a command.
        elif words:
            self.run(shell, words, can_move)
        if shell.is_changed or shell.has_moved and operator not in ("&&", "|"):
            shell.directory, shell.has_moved = None, False

    def run(self, shell, words, can_move):
        directory, rest, is_certain = self.unwrap(shell, words)
        values = [word.value for word in rest]
        position = next((index for index, value in enumerate(values) if not value.startswith("-")), None)
        if position is None:
            return
        name = values[position]
        is_certain = is_certain and (rest[position].is_literal or name == "[")
        if os.path.basename(values[0]) in SHELLS:
            self.inner_shell(_Shell(directory, shell.is_changed or not is_certain), rest)
        elif name == "eval":
            self.found += [_UNKNOWN] if _names_flag(" ".join(values)) else []
        else:
            self.found.append(Command([word[:2] for word in rest], directory, is_certain and not shell.is_changed))
        if not is_certain or name in _CHANGERS or name in _HARMLESS and not all(
                _HARMLESS[name].fullmatch(value) for value in values[position + 1:]):
            shell.is_changed = True
        elif name in ("cd", "chdir", "pushd", "popd"):
            is_plain = can_move and len(words) == 2 and name == "cd" and words[1].is_literal
            shell.directory = _after_cd(shell.directory, words[1].value) if is_plain else None
            shell.has_moved = shell.directory is not None

    def unwrap(self, shell, words):
        """(directory, words behind the wrappers, whether the shell certainly starts them)."""
        start, values = shell.directory or "/", [word.value for word in words]
        try:
            cwd, _, rest, is_aborted = self.peel(values, cur_cwd=start)
        except (RuntimeError, OSError):
            return None, words, False
        split = len(words) - len(rest)
        if split < 0 or values[split:] != rest:     # `env -S` has made them from a text.
            return None, [Word(value, False, value) for value in rest], True
        # Only `env` takes an assignment that the shell has not taken.
        env = next((index for index in range(split) if os.path.basename(values[index]) == "env"), split)
        is_certain = all(word.is_literal and (index > env or not _ASSIGNMENT.match(word.value))
                         for index, word in enumerate(words[:split]))
        is_same = not is_aborted and str(cwd) == os.path.realpath(start)
        return shell.directory if is_same else None, words[split:], is_certain

    def inner_shell(self, shell, words):
        """What another shell runs. A startup file can change its directory and the meaning of every word."""
        index, has_text = 1, False
        if os.path.basename(words[0].value) not in _WITHOUT_STARTUP or "BASH_ENV" in os.environ:
            shell.directory, shell.is_changed = None, True
        while index < len(words) and words[index].value.startswith("-"):
            option = words[index].value
            if not _SHELL_OPTION.fullmatch(option) or option.endswith("o") and not all(
                    _SET.fullmatch(word.value) for word in words[index + 1:index + 2]):
                break
            if _LOGIN.fullmatch(option):
                shell.directory, shell.is_changed = None, True
            has_text = has_text or "c" in option and not option.startswith("--")
            index += 2 if option.endswith("o") else 1
        operand = words[index] if index < len(words) else None
        if has_text and operand and operand.is_literal and not operand.value.startswith("-"):
            if os.path.basename(words[0].value) in ("sh", "dash") and _NOT_IN_SH.search(operand.value):
                raise Unreadable
            inner = _Reader(operand.value, self.peel)
            inner.list(shell, "")
            self.found += inner.found
        elif operand and not has_text and not operand.value.startswith("-"):    # a script
            self.found.append(Command([word[:2] for word in words], shell.directory, not shell.is_changed))
        elif _names_flag(" ".join(word.value for word in words) if operand else self.text):
            self.found.append(_UNKNOWN)
