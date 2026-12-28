"""Machine-wide cap for coding Workers. See references/wip-cap.md."""


class Waiting(Exception):
    """A command that has to wait. It leaves the origin transaction without a write and carries the answer (I-3)."""

    def __init__(self, answer):
        super().__init__(answer["outcome"])
        self.answer = answer


def failure(code, detail=""):
    """A refusal that the CLIs print in full. They show the text only of a plain ValueError."""
    error = ValueError(f"{code}: {detail}" if detail else code)
    error.wip_code = code
    return error


def code_of(error):
    return getattr(error, "wip_code", None) or str(error).split("\n", 1)[0][:200]
