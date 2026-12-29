"""Offline archive of one session: a single HTML file without scripts, controls, links or external references."""
import base64
from dataclasses import replace
import hashlib
from html import escape
import os
from pathlib import Path

from standing import registry
from standing.location import open_directory

from . import view

ROOT = Path(__file__).resolve().parents[1]
STYLES = (ROOT / "retry/web/style.css", ROOT / "autonomous_audit/web/audit.css")
REPORTS_DIR = "reports"


class Markup(str):
    """HTML built by _tag(). Any other string is recorded or literal text and is escaped."""


def _tag(name, *children, cls=""):
    body = "".join(child if isinstance(child, Markup) else escape(str(child)) for child in children)
    attribute = f' class="{escape(cls)}"' if cls else ""
    return Markup(f"<{name}{attribute}>{body}</{name}>")


def _text(value, cls="text"):
    return _tag("div", value or "—", cls=cls)


def _facts(*pairs):
    return _tag("dl", *(_tag("div", _tag("dt", name), _tag("dd", _text(value))) for name, value in pairs if value),
                cls="facts")


def _list(items):
    return _tag("ul", *(_tag("li", _text(item)) for item in items), cls="options") if items else _text("")


def _card(title, *children, hint=""):
    head = _tag("div", _tag("h2", title), *([_tag("span", hint, cls="hint")] if hint else []), cls="card-head")
    return _tag("section", head, *children, cls="card")


def _place(item):
    parts = (view.text(item.get("threadLink")) or view.text(item.get("threadId")), view.text(item.get("branch")),
             view.text(item.get("stage")))
    return " · ".join(part for part in parts if part)


def _decision(row):
    risk = row["riskLevel"]
    return _tag(
        "article",
        _tag("div", _tag("span", row["id"], cls="badge"),
             _tag("span", view.RISK_LABELS.get(risk, "风险未知"), cls=f"badge risk-{risk}"
                  if risk in view.RISK_LABELS else "badge"), cls="badges"),
        _tag("h3", row["summary"], cls="text"),
        _facts(("采用方案", row["recommendedChoice"]), ("理由", row["rationale"]), ("时间", row["decidedAt"]),
               ("位置", _place(row))),
        _tag("details", _tag("summary", "当时的全部选项与依据"), _list(row["availableOptions"]),
             _text(view.evidence_text(row["evidence"]), "text quote")),
        _tag("details", _tag("summary", "纠正提示词（可选中复制）"), _text(row["correctionPrompt"], "text quote")),
        cls="decision")


def _refused(row):
    return _tag(
        "article", _tag("div", _tag("span", row["id"], cls="badge"), _tag("span", "未采纳", cls="badge"), cls="badges"),
        _tag("h3", row["summary"], cls="text"),
        _facts(("请求", row["waiverId"]), ("拒绝原因", row["reason"]),
               ("下一步", view.NEXT_LABELS.get(row["next"], row["next"])), ("时间", row["refusedAt"]), ("位置", _place(row))),
        _tag("details", _tag("summary", "当时的全部选项与依据"), _list(row["availableOptions"]),
             _text(view.evidence_text(row["evidence"]), "text quote")),
        cls="decision")


def _pending(item):
    return _tag(
        "article", _tag("div", _tag("span", view.text(item.get("id")) or "PD", cls="badge"),
                        _tag("span", "已处理" if item.get("status") == "resolved" else "等待处理", cls="badge"),
                        cls="badges"),
        _tag("h3", view.text(item.get("blockingPoint")), cls="text"),
        _facts(("原因", view.text(item.get("riskReason"))), ("影响", view.text(item.get("impactAnalysis"))),
               ("可选方案", " / ".join(view.text(option) for option in item.get("options") or ())),
               ("推荐方案", view.text(item.get("recommendedOption"))),
               ("最近确认", view.text(item.get("lastSeenAt"))), ("位置", _place(item)),
               ("依据", view.evidence_text(item.get("evidence"))),
               ("处理依据", view.text(item.get("resolutionEvidence"))),
               ("处理时间", view.text(item.get("resolvedAt")))),
        cls="decision")


def _cleanup(data):
    schedule = view.schedule(data)
    status = view.text(schedule.get("cleanupStatus")) or "unset"
    parts = []
    if status == "failed":
        parts.append(_tag("p", "定时巡检任务删除失败，请在 T3 Code 中手动删除：",
                          _tag("bdi", view.text(schedule.get("scheduledTaskId")) or "（无任务 ID）"), cls="notice warn"))
    parts.append(_facts(("定时任务", view.text(schedule.get("scheduledTaskId"))),
                        ("清理结果", view.CLEANUP_LABELS.get(status, status)),
                        ("清理时间", view.text(schedule.get("cleanupAt"))),
                        ("备注", view.text(schedule.get("cleanupNote")))))
    return parts


def _patrol(item):
    counts = (f"检查 {view.text(item.get('threadsChecked'))} 个线程 · 找回 "
              f"{view.text(item.get('forgottenReportsRecovered'))} 份漏报 · 代为决策 "
              f"{view.text(item.get('autoDecisionsMade'))} 项 · 新增待处理 {view.text(item.get('pendingAdded'))} 项")
    return _tag("article", _tag("h3", f"第 {view.text(item.get('seq'))} 次巡检 · {view.text(item.get('at'))}"),
                _tag("p", counts, cls="hint"), _text(view.text(item.get("summary"))), cls="decision")


def _idle(item):
    found = item.get("counts") if isinstance(item.get("counts"), dict) else {}
    counts = " · ".join(f"{label} {view.text(found.get(name))}" for name, label in view.COUNT_LABELS.items())
    return _tag("article", _tag("h3", f"发现空闲 · {view.text(item.get('at'))}"),
                _tag("p", counts, cls="hint"), _facts(("定时任务", view.text(item.get("scheduledTaskId")))), cls="decision")


def _threads(data):
    patrols = view.records(data, "patrols")
    found = view.records(data, "finalActiveThreads") or (view.records(patrols[-1], "activeThreads") if patrols else [])
    return [_tag("article", _tag("h3", view.text(item.get("title")) or view.text(item.get("threadId")), cls="text"),
                 _facts(("状态", view.text(item.get("status"))), ("阶段", view.text(item.get("stage"))),
                        ("分支", view.text(item.get("branch"))), ("线程", view.text(item.get("link")))), cls="decision")
            for item in found]


def _overview(data):
    session = view.session_row(data, False)
    targets = data.get("allowMergeTargets")
    return _card(
        "会话概览",
        _facts(("会话", session["sessionId"]), ("状态", view.STATUS_LABELS[session["status"]]),
               ("巡检状态", view.PATROL_LABELS.get(session["patrolState"], session["patrolState"])),
               ("范围", session["scopeLabel"]), ("目标分支", session["targetBranch"]),
               ("自动合并", "、".join(map(view.text, targets)) if isinstance(targets, list) and targets else "未授权"),
               ("开启时间", session["enabledAt"]), ("关闭时间", session["disabledAt"])),
        hint="这是只读存档。确认、复制和长期授权请在审阅面板中操作。")


def render(data):
    """Return the complete page as UTF-8 bytes."""
    groups = view.by_category(data)
    total = sum(map(len, groups.values()))
    body = [_overview(data)]
    if not groups:
        body.append(_card("自主决策", _tag("p", "这次会话没有替你做任何决策。", cls="empty")))
    for category, items in groups.items():
        rows = view.decision_rows(data, category, items)
        label = registry.label(category)
        key = "" if label == category else f" · {category}"
        body.append(_card(label, *map(_decision, rows), hint=f"{len(rows)} 项决策{key}"))
    refused = view.refused_rows(data)
    if refused:
        body.append(_card("已拒绝的视觉豁免", *map(_refused, refused), hint=f"{len(refused)} 项请求，均未采纳"))
    empty = _tag("p", "没有记录。", cls="empty")
    pending, patrols = view.records(data, "pendingDecisions"), view.records(data, "patrols")
    idle = view.records(data, "idleHeartbeats")
    body += [
        _card("待你处理", *(map(_pending, pending) if pending else [empty])),
        _card("巡检与清理", *_cleanup(data), *map(_idle, reversed(idle)),
              *(map(_patrol, reversed(patrols)) if patrols else [empty])),
        _card("活跃线程快照", *(_threads(data) or [empty])),
    ]
    style = "\n".join(path.read_text(encoding="utf-8") for path in STYLES)
    pin = base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii")
    policy = f"default-src 'none'; style-src 'sha256-{pin}'; base-uri 'none'; form-action 'none'"
    page = (
        '<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        f"{_tag('title', '自主决策存档 ' + data['sessionId'])}\n<style>{style}</style>\n</head>\n<body>\n"
        + _tag("header", _tag("div", _tag("div", _tag("span", "T3 Workflow", cls="eyebrow"),
                                          _tag("h1", "自主决策离线存档")),
                              _tag("span", f"{len(groups)} 类 · {total} 项决策", cls="pill"), cls="brand"), cls="bar")
        + _tag("main", *body, cls="grid") + "\n</body>\n</html>\n")
    return page.encode("utf-8", "replace")


def _tighten_reports(directory):
    """`reports` also holds the released Markdown files, so an owned directory with a wider mode is made private."""
    try:
        fd = os.open(REPORTS_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory.fd)
    except OSError:
        return      # missing or unsafe: open_directory() creates or refuses it
    try:
        info = os.fstat(fd)
        if info.st_uid == os.getuid() and info.st_mode & 0o077:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def write(ctx, data, output=None):
    """Publish the page atomically and return its path. Nothing is created when the destination is unsafe."""
    page = render(data)
    if output:
        target = Path(output).absolute()
        # The same checks apply to a chosen folder, which must already exist.
        folder, parts, name = replace(ctx, base=Path(os.path.realpath(target.parent))), (), target.name
    else:
        folder, parts, name = ctx, (ctx.project_key, REPORTS_DIR), f"{data['sessionId']}.html"
        with open_directory(ctx, ctx.project_key, create=True) as directory:
            _tighten_reports(directory)
    with open_directory(folder, *parts, create=not output) as directory:
        directory.replace(name, page)
        directory.sync_to_root()
        return directory.path / name
