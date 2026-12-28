"""Which decision categories a standing rule may cover, and for which typed actions (SR-I-3, SR-I-8).

This is an exact allow-list. A category or operation that is not listed is never eligible.
"""
from collections import namedtuple

Category = namedtuple("Category", "label operations reason")

CHOICE = ("choice",)
RESOLVE = ("group.command", "task.resolve")

_CATCH_ALL = "此类决策范围不固定，不能设置长期授权。"
_EVERY_TIME = "此类操作影响重大，每次都需要确认。"
_PR_MERGE = "平台暂时无法在合并瞬间保证目标分支，因此每次合并都需要确认。"
_HUMAN = "需要本人处理，不能由长期授权代替。"
_WAIVER = "每次视觉豁免都针对具体的截图和发现，需要单独确认。"


def _on(label, *operations):
    return Category(label, frozenset(operations), "")


def _never(label, reason):
    return Category(label, frozenset(), reason)


CATEGORIES = {
    "cr-4r-known-risk": _on("接受已知风险", ("cr.command", "accept-risk"), CHOICE),
    "cr-4d-scope-adjudication": _on("审查范围裁定", ("cr.command", "adjudicate-scope"), CHOICE),
    "rule-file-edit-4h": _on("规则文件改动", ("cr.command", "ack-rules"), CHOICE),
    "p1-dispute-or-downgrade": _on("P1 争议或降级", ("cr.command", "downgrade-p1"), CHOICE),
    "stage-advance-1-to-2": _on("进入实现阶段", ("group.command", "stage.advance", 2),
                                ("workflow.advance", "stage-1-to-2")),
    "stage-advance-2-to-3": _on("进入审查交付阶段", ("group.command", "stage.advance", 3),
                                ("workflow.advance", "stage-2-to-3")),
    "planning-only-approval": _on("批准方案", ("group.command", "plan.approve"),
                                  ("workflow.advance", "plan-approval")),
    "ui-design-signoff": _on("界面设计确认", RESOLVE, CHOICE),
    "ux-interaction-5a": _on("交互体验取舍", RESOLVE, CHOICE),
    "business-flow-change": _on("业务流程变化", RESOLVE, CHOICE),
    "plan-replan-required": _on("重新规划", RESOLVE, CHOICE),
    "step-back-cross-contract": _on("跨模块约定调整", RESOLVE, CHOICE),
    "cr-circuit-breaker-4c": _on("审查循环上限", RESOLVE, CHOICE),
    "product-fork": _on("产品方案选择", RESOLVE, CHOICE),
    "p0-defect": _on("严重缺陷处理", RESOLVE, CHOICE),
    "pr-merge-blocked-or-unlisted-target": _on("合并受阻处理", RESOLVE, CHOICE),
    "low-risk-tech-confirm": _on("低风险技术确认", RESOLVE, CHOICE),
    "general-decision": _never("一般决策", _CATCH_ALL),
    "uncertain-risk": _never("风险不明", _CATCH_ALL),
    "destructive-git-or-push": _never("破坏性 Git 操作", _EVERY_TIME),
    "production-release": _never("正式发布", _EVERY_TIME),
    "pr-auto-merge": _never("自动合并 PR", _PR_MERGE),
    "external-blocker-requires-human": _never("需要本人处理", _HUMAN),
}
# Decided only in the visual gate. It has a label and a reason, but no standing dossier can name it.
OUTSIDE = {"visual-fidelity-waiver": _never("视觉还原豁免", _WAIVER)}

CR_CATEGORIES = frozenset(
    name for name, item in CATEGORIES.items() if any(op[0] == "cr.command" for op in item.operations))
LOW_RISK_ONLY = frozenset({"low-risk-tech-confirm"})


def _find(category):
    return CATEGORIES.get(category) or OUTSIDE.get(category) if isinstance(category, str) else None


def label(category):
    item = _find(category)
    return item.label if item else category


def eligible(category):
    item = _find(category)
    return bool(item and item.operations)


def ineligible_reason(category):
    """User-facing explanation, or an empty string for an eligible category."""
    item = _find(category)
    return item.reason if item else _CATCH_ALL


def operation(action):
    """The registry key of a validated action."""
    kind = action["kind"]
    if kind == "group.command":
        command = action["command"]
        if command["op"] == "stage.advance":
            return kind, "stage.advance", command["stage"]
        return kind, command["op"]
    if kind == "cr.command":
        return kind, action["command"]
    if kind == "workflow.advance":
        return kind, action["transition"]
    return (kind,)


def permits(category, action):
    item = _find(category)
    return bool(item and operation(action) in item.operations)
