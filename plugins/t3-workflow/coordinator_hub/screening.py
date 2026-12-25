"""Remove links, local paths and credentials from one text (design section 10)."""
import re

LINK, PATH, SECRET = "（链接）", "（路径）", "（已隐藏）"

_HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
_URL = re.compile(r"\S*://\S*")
_LOCAL = re.compile(
    r"(?<![A-Za-z0-9._\-/])(?:"
    # A route such as /api/v1/users/{id} is not a path. It ends at a space, Chinese text or the end.
    rf"(?P<route>/api(?:/[A-Za-z0-9_\-:{{}}]+)+/?(?=[\s{_HAN}\u3000-\u303f\uff00-\uffef]|$))"
    r"|(?P<path>\.\.?/|~/|\\\\|[A-Za-z]:[\\/]|\.[A-Za-z0-9_\-][A-Za-z0-9._\-]*/"
    # Directly after a Chinese character, a list such as 登录/注册/找回密码 has the same form.
    rf"|(?:(?<![{_HAN}])/[^/\s]+/|/[A-Za-z0-9._][^/\s]*/)"
    # The first folder can hold spaces. A command before a branch name, such as /t3-hub and feat/x, has the same
    # form, so this needs a file extension or another folder behind it.
    rf"|(?:(?<![{_HAN}])/|/(?=[A-Za-z0-9._]))[^/\s]+(?: +[^/\s]+)+/(?=[^/]*(?:/|\.\d*[^\W\d_]))))")
_KNOWN_SECRET = re.compile(
    r"(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_|glpat-|sk-|xox[abeoprs]-|npm_|AKIA|ASIA|AIza)[A-Za-z0-9_\-]+")
_NAMED_SECRET = re.compile(r"((?:token|key|secret|password)[\"']?\s*[=:]\s*)\S+", re.IGNORECASE)
_LONG_RUN = re.compile(r"[A-Za-z0-9_\-+=]{24,}")


def has_han(text):
    return re.search(f"[{_HAN}]", text) is not None


def _hide_path(text):
    for match in _LOCAL.finditer(text):
        if match["path"]:
            # A path can hold spaces and Chinese text, so nothing marks its end.
            return text[:match.start()] + PATH
    return text


def _hide_run(match):
    for part in re.split("[-_]", match[0]):
        if len(part) >= 16 and re.search("[A-Za-z]", part) and re.search("[0-9]", part):
            return SECRET
    return match[0]


def screen(text):
    text = _hide_path(_URL.sub(LINK, text))
    text = _KNOWN_SECRET.sub(SECRET, text)
    text = _NAMED_SECRET.sub(lambda match: match[1] + SECRET, text)
    return _LONG_RUN.sub(_hide_run, text)
