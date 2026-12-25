"""The Chinese Markdown digest of a view model."""
import re

from .view import ALL_DONE, EMPTY_PARTIAL, NO_LINK, NO_ROWS, NO_ROWS_PARTIAL

DECISIONS, ROWS, CHARACTERS = 10, 12, 8000
NOTICE_CHARACTERS = 1500
# Room for the headings, the idle count and the two omitted counts.
RESERVE = 200
# A hard line break. Without it, Markdown joins the lines of an entry.
BREAK = "  \n  "

_PUNCTUATION = re.compile(r"([\\`*_\[\]<>&#|~!$])")
_LIST_START = re.compile(r"^([-+=]|[0-9]{1,9}(?=[.)]))")


def line(text):
    """One line of plain text that Markdown and HTML show unchanged."""
    text = " ".join(re.sub("[\x00-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2066-\u2069]", " ", text).split())
    text = _PUNCTUATION.sub(r"\\\1", text.replace("@", "＠"))
    text = _LIST_START.sub(lambda match: match[1] + "\\" if match[1].isdigit() else "\\" + match[1], text)
    # GitHub also turns a bare www. address into a link.
    return re.sub(r"(?i)\b(www)\.", r"\1\\.", text)


def _open(link):
    return f"[打开 Coordinator]({link})" if link else NO_LINK


def _decision(item):
    return BREAK.join([f"- **{line(item['repo'])} · {line(item['title'])}** · {item['waitedText']}",
                       line(item["question"]), line(item["recommendation"]), _open(item["link"])])


def _row(item):
    parts = [f"- **{line(item['repo'])} · {line(item['title'])}**"]
    if item["problems"]:
        extra = [f"另有 {len(item['others'])} 项"] if item["others"] else []
        parts += ["；".join(line(problem) for problem in item["problems"]), *extra]
    else:
        parts.append(line(item["statusText"]))
    if item["track"]:
        parts.append(f"第 {item['track']}/3 阶段")
    return " · ".join(parts) + BREAK + _open(item["link"])


def _whole_entries(entries, limit, room):
    """The first entries that fit without cutting one, and the number of the others."""
    shown = []
    for entry in entries[:limit]:
        if len(entry) + 1 > room:
            break  # A shorter entry further down must not take the place of a more important one.
        shown.append(entry)
        room -= len(entry) + 1
    return shown, len(entries) - len(shown), room


def render(state):
    notices, hidden, _room = _whole_entries([f"> {line(text)}\n>" for text in state["notices"]], 200,
                                            NOTICE_CHARACTERS)
    if hidden:
        notices.append(f"> 另有 {hidden} 个项目未能完整读取")
    active = [row for row in state["coordinators"] if row["state"] != "idle"]
    idle = len(state["coordinators"]) - len(active)
    room = CHARACTERS - RESERVE - sum(len(text) + 1 for text in notices)
    # Progress keeps some room even if long questions fill their part.
    first = room * 3 // 5
    decisions, more_decisions, left = _whole_entries([_decision(item) for item in state["decisions"]], DECISIONS, first)
    rows, more_rows, _room = _whole_entries([_row(item) for item in active], ROWS, room - first + left)
    if not state["decisions"]:
        decisions = [EMPTY_PARTIAL if state["partial"] else ALL_DONE]
    if more_decisions:
        decisions.append(f"\n另有 {more_decisions} 项待答复未列出")
    if not active and not idle:
        rows = [NO_ROWS_PARTIAL if state["partial"] else NO_ROWS]
    if idle:
        rows.append(f"\n{idle} 个空闲协调器")
    if more_rows:
        rows.append(f"\n另有 {more_rows} 个协调器未列出")
    head = ["# Coordinator 总控台", "", *([*notices, ""] if notices else [])]
    return "\n".join([*head, "## 待你答复", "", *decisions, "", "## 整体进度", "", *rows]) + "\n"

