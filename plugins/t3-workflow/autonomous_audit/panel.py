"""Panel app: review decisions, confirm them, and manage standing rules. The only place that creates a rule."""
import sys

from standing import audit, context, registry, store
from standing.location import UnsafeLocation
from webpanel import loopback

from . import confirmations, sessions, view
from .archive import ROOT

NAME = "自主决策审阅面板"
WEB = ROOT / "autonomous_audit/web"
STATIC = {
    "/": (WEB / "index.html", "text/html"),
    "/style.css": (ROOT / "retry/web/style.css", "text/css"),
    "/audit.css": (WEB / "audit.css", "text/css"),
    "/app.js": (WEB / "app.js", "text/javascript"),
}
AUDIT_PAGE, AUDIT_PAGE_MAX = 10, 100
# action: (required fields, optional fields)
ACTIONS = {
    "confirm": ({"category", "decisions"}, set()),
    "rule.create": ({"category", "digest"}, {"scope"}),
    "rule.move": ({"category", "from", "to", "digest"}, set()),
    "rule.revoke": ({"category", "scope", "digest"}, set()),
    "audits.page": ({"offset", "limit"}, set()),
}
_MESSAGES = (
    (store.StaleRules, "长期授权刚刚在别处被修改，页面已更新。请核对后重试。"),
    (store.ScopeConflict, "目标范围里已经有这一类的授权。请先撤销其中一条，再调整范围。"),
    (store.RuleNotFound, "这条授权已经不存在，请刷新页面。"),
    (store.CorruptStore, "长期授权文件已损坏或版本不受支持。为保护原有内容，没有做任何更改。"),
    (UnsafeLocation, "数据存放位置不安全，没有做任何更改。"),
)


def _explain(exc):
    for kind, message in _MESSAGES:
        if isinstance(exc, kind):
            return message
    return str(exc) if isinstance(exc, store.IneligibleCategory) else f"操作没有完成，请稍后重试（{exc}）"


def _parse(body):
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        raise ValueError("不支持的操作。")
    required, optional = ACTIONS[body["action"]]
    given = set(body) - {"action"}
    if required - given or given - required - optional:
        raise ValueError("请求的字段不正确。")
    if any(not isinstance(body[name], str) for name in given & {"category", "digest", "scope", "from", "to"}):
        raise ValueError("请求的字段类型不正确。")
    return body["action"]


def _seen(decisions):
    if not isinstance(decisions, list) or not decisions or any(
            not isinstance(item, dict) or set(item) != {"id", "digest"}
            or not all(isinstance(value, str) for value in item.values()) for item in decisions):
        raise ValueError("确认内容不正确。")
    return decisions


class AuditPanelApp:
    """Rules and audits always belong to the repository. A --scope session only changes where the session is stored."""

    def __init__(self, ctx, source, scope=""):
        self.ctx, self.source, self.scope = ctx, source, scope

    def _for_write(self):
        # Worktrees may have been added since the panel started, and no file may be written inside one of them.
        return context.resolve(self.ctx.repo, expected_project_key=self.ctx.project_key)

    def _rules(self):
        try:
            rules = store.read_rules(self.ctx)
        except (ValueError, OSError) as exc:
            return None, {"digest": None, "error": _explain(exc), "items": []}
        return rules, {"digest": rules.digest, "error": None, "items": rules.rows(self.ctx.project_key)}

    def _audits(self, offset=0, limit=AUDIT_PAGE):
        found = {"total": 0, "offset": offset, "limit": limit, "items": [], "error": None}
        try:
            page = audit.page(self.ctx, limit=limit, offset=offset)
        except (ValueError, OSError) as exc:
            return {**found, "error": f"无法读取使用记录（{exc}）"}
        damaged = f"有 {page.unreadable} 条使用记录已损坏，未显示。" if page.unreadable else None
        return {**found, "total": page.total, "items": page.receipts, "error": damaged}

    def _categories(self, data, rules):
        try:
            receipts = confirmations.load(sessions.scope_context(self.ctx, self.scope), self.source.session_id)
        except (ValueError, OSError):
            receipts = {}       # shown as not confirmed; confirming again reports the problem
        rows = []
        for category, items in view.by_category(data).items():
            decisions = view.decision_rows(data, category, items)
            # Standing rules do not apply in scoped contexts, so no rule is shown as effective there.
            rule = rules.effective(self.ctx.project_key, category) if rules and not self.scope else None
            confirmed = confirmations.covers(receipts, category, decisions)
            if category == "peer-inquiry":
                self._add_outcomes(data["sessionId"], items, decisions)
            rows.append({
                "category": category, "label": registry.label(category), "eligible": registry.eligible(category),
                "ineligibleReason": registry.ineligible_reason(category),
                "confirmed": confirmed,
                "rule": rule and {"ruleId": rule.rule_id, "scope": rule.scope, "revision": rule.revision},
                "decisions": decisions,
            })
        return rows

    def _add_outcomes(self, session, items, decisions):
        """Show what became of each inquiry. A closed session takes no entry, so its journal is read at each request."""
        from inquiry.sessions import outcomes
        found = outcomes(self.ctx.common_dir, session) if self.ctx.common_dir else {}
        for (name, item), row in zip(items, decisions):
            if not str(item.get("dedupeKey")).endswith("-outcome"):
                row["peerInquiry"] = {"outcome": found.get((item.get("threadId"), name), "unreadable")}

    def state(self):
        rules, rules_view = self._rules()
        data = self.source.load() if self.source else {}
        rows = self._categories(data, rules) if data else []
        refused, idle = view.refused_rows(data), view.records(data, "idleHeartbeats")
        return {
            "schemaVersion": 1, "mode": "session" if data else "rules-only", "projectKey": self.ctx.project_key,
            "session": view.session_row(data, bool(self.scope)) if data else None,
            "progress": {"confirmed": sum(row["confirmed"] for row in rows), "total": len(rows)},
            "categories": rows, "pendingDecisions": view.records(data, "pendingDecisions"),
            **({"refusedWaivers": refused} if refused else {}), **({"idleHeartbeats": idle} if idle else {}),
            "patrols": view.records(data, "patrols"), "schedule": view.schedule(data),
            "rules": rules_view, "audits": self._audits(),
        }

    def handle_action(self, body):
        action = _parse(body)
        if action == "audits.page":
            offset, limit = body["offset"], body["limit"]
            if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= AUDIT_PAGE_MAX:
                raise ValueError("分页参数不正确。")
            return {"audits": self._audits(offset, limit)}
        try:
            extra = self._confirm(body) if action == "confirm" else self._change_rule(action, body)
        except confirmations.Outdated as exc:
            raise loopback.Conflict(str(exc), self.state()) from exc
        except (store.StaleRules, store.ScopeConflict) as exc:
            raise loopback.Conflict(_explain(exc), self.state()) from exc
        return {"state": self.state(), **extra}

    def _confirm(self, body):
        if not self.source:
            raise ValueError("当前没有可确认的会话。")
        seen = _seen(body["decisions"])
        try:
            ctx = sessions.scope_context(self._for_write(), self.scope)
            confirmations.confirm(ctx, self.source, body["category"], seen)
        except UnsafeLocation as exc:
            raise ValueError(_explain(exc)) from exc
        return {}

    def _change_rule(self, action, body):
        category, digest = body["category"], body["digest"]
        if action == "rule.create":
            self._require_displayed(category)
        try:
            ctx = self._for_write()
            if action == "rule.create":
                store.create_rule(ctx, category, body.get("scope", "project"), digest,
                                  session_id=self.source.session_id)
            elif action == "rule.move":
                store.move_rule(ctx, category, body["from"], body["to"], digest)
            else:
                return {"effective": store.revoke_rule(ctx, category, body["scope"], digest).effective}
        except (store.StaleRules, store.ScopeConflict):
            raise
        except ValueError as exc:
            raise ValueError(_explain(exc)) from exc
        return {}

    def _require_displayed(self, category):
        """A rule starts from a decision the user is looking at, in a session where rules apply."""
        if not self.source or self.scope:
            raise ValueError("只有本项目的自主会话可以新增长期授权。")
        if category not in view.by_category(self.source.load()):
            raise ValueError("当前会话没有这一类决策。")


def serve(repo, selector, *, scope="", rules_only=False, idle=1800):
    ctx = context.resolve(repo)
    source = None if rules_only else sessions.find(sessions.scope_context(ctx, scope), selector)
    loopback.serve(AuditPanelApp(ctx, source, scope if source else ""), STATIC, idle)


def launch(script, repo, selector, *, scope="", rules_only=False, idle=1800, t3_preview=False):
    command = [sys.executable, "-I", "-B", str(script), "serve", f"--repo={repo}", f"--idle={idle}",
               f"--group={selector.group}", f"--target-ref={selector.target_ref}",
               f"--coordinator={selector.coordinator}", f"--scope={scope}"]
    command += ["--session", selector.session] if selector.session else []
    command += ["--rules-only"] if rules_only else []
    loopback.launch(command, NAME, t3_preview=t3_preview)
