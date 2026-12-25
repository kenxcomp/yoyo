"""One view model for the panel and the digest, from the facts of a scan and the supplied texts (design section 7)."""
from datetime import datetime, timezone
import re
from urllib.parse import quote, unquote

from communication.contracts import digest

from .pending import utc_time
from .screening import screen

DELAY_SECONDS = 15 * 60
PAGE = 20
TITLE_LIMIT = 1000

NO_TITLE = "未命名任务"
NO_TEXT = "有一项决定等你答复"
NOT_EXPLAINED = "中文说明还没有准备好，可以打开 Coordinator 查看。"
NO_ORIGINAL = "原文暂时无法读取，请打开 Coordinator 查看。"
NO_LINK = "请在 T3 侧边栏打开对应的 Coordinator。"
ALL_DONE = "全部已处理，暂无待你答复"
NO_ROWS = "没有进行中的 Coordinator"
NO_ROWS_PARTIAL = "暂时无法确认整体进度，部分项目未能读取。"
EMPTY_PARTIAL = "暂时没有找到待答复的问题，部分项目未能读取。"
UNAVAILABLE = "暂时无法读取项目记录，请稍后重试。"
DISPATCHER = {"bound": "已安排后台调度", "none": "等待安排后台调度", "unknown": "暂时无法确认后台调度状态"}
STAGES = {1: "正在规划方案", 2: "正在实现与测试", 3: "正在审查与交付"}
STATES = ("abnormal", "waiting", "running", "unknown", "idle")

_LEAD_LINK = re.compile(r"\[([^\x00-\x1f\x7f]*)\]\((t3-thread://v2/[^()\[\]\s\x00-\x1f\x7f]+)\)")
_THREAD = re.compile(r"t3-thread://v2/([^/?#()\[\]\s]+)/([^/?#()\[\]\s]+)")
_PULL = re.compile(r"https://github\.com/[A-Za-z0-9](?:[A-Za-z0-9-]*)/(?!\.{1,2}/)[A-Za-z0-9._-]+/pull/([1-9][0-9]*)")


def thread_link(lead_link, thread, environment):
    """The canonical link to the current Coordinator, or None if the record does not prove one."""
    match = _LEAD_LINK.fullmatch(lead_link) if isinstance(lead_link, str) else None
    # `](` inside the label would be a second link.
    target = _THREAD.fullmatch(match[2]) if match and "](" not in match[1] else None
    parts = [_canonical(part) for part in target.groups()] if target else [None, None]
    # T3 writes the thread ID into the link as it is, also when the ID itself holds an escape such as %3A.
    if None in parts or thread not in (parts[1], target[2]):
        return None
    if environment and environment != "local" and environment != parts[0]:
        return None
    return match[2]


def _canonical(segment):
    """The decoded segment if encoding it again gives the same text. app.js applies the same rule.

    A colon can stay unescaped, because T3 links to a launched thread as `mcp:launch:…`.
    """
    try:
        text = unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return None
    if text in (".", "..") or re.search(r"[\x00-\x1f\x7f/\\()\[\]]", text) \
            or quote(text, safe="!*'") != segment.replace(":", "%3A"):
        return None
    return text


def _clean(value):
    """Lone surrogates cannot be encoded in a response."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


def _safe(text):
    return screen(_clean(text[:TITLE_LIMIT]))


def _known_time(value, now):
    """A recorded time that lies in the past, or None."""
    moment = utc_time(value)
    return moment if moment is not None and moment <= now else None


def _oldest_first(moment):
    return (moment is None, moment or 0)


def _newest_first(moment):
    return (moment is None, -(moment or 0))


def _waited(since, now):
    if since is None:
        return "等待时长未知"
    minutes = int((now - since) // 60)
    if minutes < 1:
        return "刚刚提出"
    if minutes < 60:
        return f"已等待 {minutes} 分钟"
    return f"已等待 {minutes // 60} 小时" if minutes < 24 * 60 else f"已等待 {minutes // (24 * 60)} 天"


def _group_title(group):
    return _safe(group.get("stream") or group["targetRef"].removeprefix("refs/heads/"))


def _task_title(task):
    return _safe(task["title"]) if task["title"] else NO_TITLE


def _pull_request(task):
    urls = task["prUrls"] if task else []
    if urls is None:
        return {"text": "暂时无法确认", "url": None}
    if not urls:
        return {"text": "尚未创建", "url": None}
    if len(urls) > 1:
        return {"text": "PR 信息不一致，请打开 Coordinator 查看", "url": None}
    match = _PULL.fullmatch(urls[0])
    if match:
        return {"text": f"PR #{match[1]}", "url": urls[0]}
    # Another host gives no link. Its number is still useful if the address ends with one.
    number = re.search(r"/([1-9][0-9]{0,9})$", urls[0])
    return {"text": f"PR #{number[1]}" if number else "暂时无法确认", "url": None}


class _Row:
    """One active Coordinator while its state is decided."""

    def __init__(self, repository, group, now):
        self.repository, self.group, self.now = repository, group, now
        self.repo = _safe(repository["name"])
        self.link = thread_link(group.get("leadLink"), group["leadThreadId"], group.get("environment"))
        # The health facts know the worktree, so they replace the first estimate of the group record.
        health = group.get("health") or {"live": group["live"], "problems": [], "tasks": []}
        self.tasks = {task["id"]: task for task in [*group["tasks"], *health["tasks"]]}
        self.decisions = sorted(group["decisions"], key=lambda item: (
            _oldest_first(_known_time(item["createdAt"], now)), item["id"]))
        self.has_bad_clock = False
        self.problems = self._shown_problems(health["problems"])
        self.is_live = health["live"]

    def _shown_problems(self, problems):
        shown = []
        for problem in problems:
            since = _known_time(problem["since"], self.now)
            if not problem["immediate"]:
                if since is None:
                    self.has_bad_clock = True
                    continue
                if self.now - since < DELAY_SECONDS:
                    continue
            shown.append((_oldest_first(since), problem))
        return [problem for _key, problem in sorted(shown, key=lambda item: item[0])]

    @property
    def state(self):
        tasks = self.tasks.values()
        if self.problems:
            return "abnormal"
        if self.decisions:
            return "waiting"
        if self.is_live or any(task["open"] for task in tasks):
            return "running"
        return "unknown" if any(task["unreadable"] and not task["closed"] for task in tasks) else "idle"

    def _representative(self):
        cause = self.problems[0]["task"] if self.problems else self.decisions[0]["task"] if self.decisions else None
        if cause in self.tasks:
            return self.tasks[cause]
        tasks = list(self.tasks.values())
        open_tasks = [task for task in tasks if task["open"]]
        for candidates, moment in (
                ([task for task in open_tasks if task["isV2"] and task["running"] and not task["event"]], "createdAt"),
                (open_tasks, "createdAt"),
                ([task for task in tasks if task["unreadable"] and not task["closed"]], "createdAt"),
                ([task for task in tasks if task["delivered"]], "createdAt"),
                ([task for task in tasks if task["settled"]], "settledAt")):
            if candidates:
                return min(candidates, key=lambda task: (_newest_first(utc_time(task[moment])), task["id"]))
        return None

    def _status(self, state, task):
        if state == "abnormal":
            return self.problems[0]["sentence"]
        if state == "waiting":
            return "待你答复"
        if state == "unknown":
            return "暂时无法确认进度"
        if state == "idle":
            return "已交付" if task and task["delivered"] else "空闲"
        if task and task["cleaning"]:
            return "正在清理收尾"
        if not task or not task["open"]:
            return "进行中"
        if task["event"] == "stage.completed":
            return "正在进入下一阶段"
        if task["event"]:
            return "进行中"
        return STAGES.get(task["track"], "进行中") if task["running"] else "等待开始"

    def sort_key(self):
        state = self.state
        if state == "abnormal":
            moment = _oldest_first(_known_time(self.problems[0]["since"], self.now))
        elif state == "waiting":
            moment = _oldest_first(_known_time(self.decisions[0]["createdAt"], self.now))
        else:
            moment = _newest_first(utc_time(self.group.get("updatedAt")))
        return STATES.index(state), moment, self.group["groupId"], self.repository["key"]

    def as_dict(self):
        state, task = self.state, self._representative()
        others = [_task_title(item) for item in self.tasks.values() if item["open"] and item is not task]
        status = self._status(state, task)
        return {
            "id": digest([1, self.repository["key"], self.group["groupId"]]), "repo": self.repo,
            "title": _task_title(task) if task else _group_title(self.group), "state": state,
            "statusText": f"{status} · 另有 {len(others)} 项" if others else status,
            "track": task["track"] if task else None,
            "branch": _safe(task["branch"]) if task and task["branch"] else None, "pr": _pull_request(task),
            "dispatcher": DISPATCHER[self.group["dispatcher"]], "others": others,
            "problems": list(dict.fromkeys(problem["sentence"] for problem in self.problems)), "link": self.link}


def _rows(result):
    return [_Row(repository, group, result["finishedAt"])
            for repository in result["repositories"] for group in repository["groups"]]


def _ordered_decisions(rows):
    """[(row, decision)], the longest wait first and unknown waits last."""
    found = [(row, decision) for row in rows for decision in row.decisions]
    return sorted(found, key=lambda item: (
        _oldest_first(_known_time(item[1]["createdAt"], item[0].now)), item[0].repository["key"],
        item[0].group["groupId"], item[1]["id"]))


def _decision_title(row, decision):
    task = row.tasks.get(decision["task"])
    return _task_title(task) if task else _group_title(row.group)


def _decision(row, decision, texts):
    original, text = decision["original"], texts.get(decision["key"])
    explained = original is not None and text is not None
    if explained:
        question, recommendation = text["question"], "建议：" + text["recommendation"]
    else:
        question, recommendation = NO_TEXT, NO_ORIGINAL if original is None else NOT_EXPLAINED
    return {"key": decision["key"], "repo": row.repo, "title": _decision_title(row, decision), "question": question,
            "recommendation": recommendation, "explained": explained, "original": original,
            "waitedText": _waited(_known_time(decision["createdAt"], row.now), row.now), "link": row.link}


def _notices(result, rows):
    late = {id(row.repository) for row in rows if row.has_bad_clock}
    notices = []
    for repository in result["repositories"]:
        if repository["coverage"] == "failed":
            text = "暂时无法读取"
        elif repository["coverage"] == "partial" or id(repository) in late:
            text = "部分记录暂时无法读取"
        elif repository["unknown"]:
            text = "有一项状态暂时无法识别"
        else:
            continue
        notices.append(f"{_safe(repository['name'])}：{text}")
    return notices


def _is_unavailable(result):
    coverage = {repository["coverage"] for repository in result["repositories"]}
    return "failed" in coverage and not coverage & {"ok", "partial"}


def _timestamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build(result, texts=()):
    """result: {"finishedAt", "repositories"} of scan.py. texts: the validated texts of the input."""
    by_key = {text["key"]: text for text in texts}
    rows = _rows(result)
    notices = _notices(result, rows)
    return _clean({
        "schemaVersion": 1, "generatedAt": _timestamp(result["finishedAt"]),
        "status": "unavailable" if _is_unavailable(result) else "ready", "partial": bool(notices), "notices": notices,
        "decisions": [_decision(row, decision, by_key) for row, decision in _ordered_decisions(rows)],
        "coordinators": [row.as_dict() for row in sorted(rows, key=_Row.sort_key)]})


def unavailable(now):
    return {"schemaVersion": 1, "generatedAt": _timestamp(now), "status": "unavailable", "partial": True,
            "notices": [UNAVAILABLE], "decisions": [], "coordinators": []}


def pending_page(result, offset):
    """The original texts for the invoking agent, one page at a time."""
    rows = _rows(result)
    found = _ordered_decisions(rows)
    page = [{"key": decision["key"], "repo": row.repo, "title": _decision_title(row, decision),
             **(decision["original"] or {"question": None, "options": [], "recommendation": None})}
            for row, decision in found[offset:offset + PAGE]]
    return _clean({"version": 1, "offset": offset, "remaining": max(0, len(found) - offset - len(page)),
                   "partial": bool(_notices(result, rows)), "decisions": page})
