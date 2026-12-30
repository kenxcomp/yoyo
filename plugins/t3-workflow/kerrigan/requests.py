"""New requirements of the user: `request`, the launch of a coordinator, its receiver, and `dismiss`."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from communication.contracts import digest, require
from communication.group_store import GROUPS_DIR_NAME, canonicalize_slot, find_group, groups_root, repo_groups_lock
from communication.state import common
from crossrepo import discovery, guard, host, routes
from sidebar.layout import LOCAL
from sidebar.records import Index

from . import inbox, registry, replies, store, wire
from .store import CHOOSING, CLAIMED, CLOSED, ITEMS, REQUESTS, SENT, Stop

DISCOVER_AGE, SEND_AGE = 300, 60
_ASK = "Name the branch that a new coordinator starts from."
_NO_DEFAULT = {
    "origin_missing": "This repository has no `origin`, so there is no certain default branch. A new coordinator "
                      "starts from a local branch.",
    "origin_unreachable": "`origin` did not answer, so the default branch is not certain.",
    "remote_head_missing": "`origin` names no default branch.",
    "local_head_missing": "The default branch is not recorded in this checkout.",
    "head_stale": "The default branch of `origin` differs from the one that is recorded in this checkout.",
}


# ---- the hub side ----
def _ordered(state, row, run):
    """The answer to a command whose request has already left the choice. Nothing is sent in a later run."""
    label = store.label(state, row)
    if row["state"] == SENT and row["run"] == run:
        return _ready(label, row)
    outcome = "closed" if row["state"] == CLOSED else "unconfirmed"
    raise Stop(outcome, label=label, reason=row["reason"], link=row["link"])


def _ready(label, row):
    return {"outcome": "ready", "label": label, "requestId": row["id"], "link": row["link"],
            "autonomous": row["target"]["autonomous"], "hostCall": row["call"]}


def request(args):
    state, quotes = registry.fence(store.read(), args), wire.quotes(args.quotes)
    talk = replies.Transcript(args.thread, args.own_read)
    return (_continue if args.continued else _new)(args, state, talk, quotes)


def _new(args, state, talk, quotes):
    require(args.choose is None, "--choose needs --continue")
    require(args.branch is not None or args.stream is None, "--stream needs --branch")
    require(args.group is None or args.branch is None, "--group and --branch exclude each other")
    require(any((args.project, args.path, args.name)), "one of --project, --path and --name is needed")
    selection = {name: getattr(args, name) for name in ("project", "path", "name", "environment")}
    slot = canonicalize_slot(target_ref=args.branch, stream=args.stream) if args.branch else {"targetRef": None}
    chosen = {"group": args.group, "targetRef": slot["targetRef"], "stream": args.stream and slot["stream"],
              "confirmed": False}
    context = wire.context(args.context)
    host.Selection(args, None)
    statement = digest([quotes, selection, chosen, context])
    row = next((row for row in state[REQUESTS] if statement in row["statements"] and row["hub"] == args.thread), None)
    if row and row["state"] != CHOOSING:
        return _ordered(state, row, talk.run)
    said = replies.Statement(talk, quotes)
    if row is None:
        wire.check_requirement(quotes, context)
        # The requirement is on disk before anything else can fail.
        with store.change() as state:
            registry.fence(state, args)
            row = store.add(state, REQUESTS, CHOOSING, id="kq-" + uuid4().hex, epoch=args.epoch, hub=args.thread,
                            run=talk.run, statements=[statement], quotes=said.rows, context=context,
                            selection=selection, chosen=chosen, offers=[], shownGroups=[])
    return Case(args, talk, store.label(state, row), row, chosen, statement).run()


def _continue(args, state, talk, quotes):
    given = (args.project, args.path, args.name, args.environment, args.group, args.context)
    require(all(value is None for value in given), "--continue takes no project, --group or --context")
    kind, row = store.find(state, args.continued)
    if kind != REQUESTS:
        raise Stop("unknown_item")
    label, statement = store.label(state, row), digest([quotes, args.choose, args.branch, args.stream])
    if row["state"] != CHOOSING:
        return _ordered(state, row, talk.run if statement in row["statements"] else None)
    choices = (args.choose is not None) + (args.branch is not None)
    require(choices == bool(row["prompt"]), "--continue needs --choose or --branch" if row["prompt"] else
            "this request has no open choice; run --continue without --choose and --branch")
    require(args.branch is None or row["outcome"] != "ambiguous", "the project comes first; choose it with --choose")
    block = wire.request(label, row) if row["prompt"] else None
    if block and statement in row["statements"]:
        return {"outcome": row["outcome"], "label": label, "text": block}
    said, chosen = replies.Statement(talk, quotes), dict(row["chosen"])
    if block is None:
        # An earlier run broke off before there was anything to choose from.
        return Case(args, talk, label, row, chosen, statement).run()
    said.check_shown(label, row["rev"], wire.request_texts(label, row), block)
    offer = {}
    if args.choose is not None:
        require(1 <= args.choose <= len(row["offers"]), "--choose names no offer of this request")
        offer = row["offers"][args.choose - 1]
        chosen.update({name: value for name, value in offer.items() if name != "text"},
                      confirmed=offer.get("targetRef") is not None or chosen["confirmed"])
    else:
        chosen.update(_named_slot(args, said, chosen), group=None, confirmed=True)
    row = {**row, "quotes": [*row["quotes"], *said.rows]}
    return Case(args, talk, label, row, chosen, statement).run()


def _named_slot(args, said, chosen):
    """The slot that the user named. Both names stand in the quotes, or in the open question."""
    slot = canonicalize_slot(target_ref=args.branch, stream=args.stream)
    for value, known in ((slot["targetRef"].removeprefix("refs/heads/"), (chosen["targetRef"] or "")[11:]),
                         (slot["stream"], chosen["stream"])):
        if value and value != known and not any(replies.names(row["text"], value) for row in said.rows):
            raise Stop("not_human", reason=f"the user did not name {value}")
    return {"targetRef": slot["targetRef"], "stream": slot["stream"]}


class Case:
    """One stored requirement on its way to a coordinator."""

    def __init__(self, args, talk, label, row, chosen, statement):
        self.args, self.talk, self.label = args, talk, label
        self.row, self.chosen, self.statement, self.receipt = row, chosen, statement, None

    def run(self):
        try:
            return self._route()
        except Stop as exc:
            exc.result.setdefault("label", self.label)
            if self.receipt:
                exc.result["receipt"] = self.receipt
            raise

    @contextmanager
    def _change(self):
        """The stored request, still open, with the user's choice."""
        with store.change() as state:
            registry.fence(state, self.args)
            row = next(row for row in state[REQUESTS] if row["number"] == self.row["number"])
            if row["state"] != CHOOSING or row["rev"] != self.row["rev"]:
                raise Stop("unconfirmed" if row["state"] != CHOOSING else "item_changed", text=wire.request(
                    store.label(state, row), row))
            if self.statement and self.statement not in row["statements"]:
                row["statements"].append(self.statement)
            row.update(quotes=self.row["quotes"], chosen=self.chosen)
            yield state, row

    def _offer(self, outcome, prompt, offers=(), groups=(), **extra):
        """Store an open choice. Another choice is a new revision, so an old answer never fits it."""
        if outcome != "ambiguous":
            self.chosen.update(confirmed=False, group=None)
        with self._change() as (state, row):
            new = {"prompt": prompt, "offers": list(offers)}
            if row["prompt"] and any(row[name] != value for name, value in new.items()):
                row["rev"] += 1
            row.update(new, outcome=outcome, shownGroups=[group["groupId"] for group in groups])
            label = store.label(state, row)
            return {"outcome": outcome, "label": label, "text": wire.request(label, row), **extra}

    # ---- the project ----
    def _project(self):
        """The local project, or the outcome that ends the search."""
        project, given = self.chosen.get("project"), self.row["selection"]
        if self.chosen.get("environmentId", LOCAL) != LOCAL:
            selected = {"outcome": "remote_only", "projectId": project, **{
                name: self.chosen[name] for name in ("environmentId", "workspaceRoot")}}
        else:
            args = {"project": project, "path": None, "name": None, "environment": None} if project else given
            selected = host.Selection(SimpleNamespace(**args, projects=self.args.projects, environment_links=(
                self.args.environment_links), linked_projects=self.args.linked_projects), None).resolve()
        if selected["outcome"] in ("local", "ambiguous"):
            return selected
        if selected["outcome"] == "evidence_required":
            raise Stop(**selected)
        with self._change() as (state, row):
            store.end(state, row, selected["outcome"])
            told = inbox.tell(state, REQUESTS, row, self.talk)
        self.receipt = told["receipt"]
        raise Stop(**selected, batch=told["batch"])

    def _ask_project(self, candidates, groups=()):
        return self._offer("ambiguous", "Which project is meant?", [{
            "text": f"{row['title']} · {row['workspaceRoot']}" + (
                "" if row["environmentId"] == LOCAL else f" · {row['environmentId']}"),
            "project": row["projectId"], "environmentId": row["environmentId"], "workspaceRoot": row["workspaceRoot"],
        } for row in candidates], groups)

    # ---- the coordinator ----
    def _route(self):
        selected = self._project()
        if selected["outcome"] == "ambiguous":
            return self._ask_project(selected["candidates"])
        # One damaged record fails here. It never means that there is no coordinator.
        repository, chosen = discovery.load_target(selected), self.chosen
        groups = discovery.active_groups(repository)
        where = selected, repository, groups
        if chosen["group"]:
            group = next((group for group in groups if group["groupId"] == chosen["group"]), None)
            return self._to_group(*where, group) if group else self._groups_changed(repository, groups)
        if chosen["confirmed"]:
            if routes.unshown_groups(groups, self.row["shownGroups"]):
                return self._groups_changed(repository, groups)
            held = routes.slot_holder(groups, chosen["targetRef"], chosen["stream"] or "")
            return self._to_group(*where, held) if held else self._launch(selected, repository, groups)
        slot = {name: chosen[name] for name in ("targetRef", "stream")} if chosen["targetRef"] else None
        found = discovery.discover(selected, slot, host.Reads(self.args.read, DISCOVER_AGE), None)
        if found["outcome"] == "evidence_required":
            raise Stop("evidence_required", calls=found["calls"], missing=found["missing"])
        if found["outcome"] == "one":
            return self._to_group(*where, repository.find(found["candidates"][0]["groupId"]))
        if found["outcome"] == "many":
            return self._offer("many", "Which coordinator gets it?", [
                self._group_offer(row["targetRef"], row["stream"], row["groupId"], row["link"])
                for row in found["candidates"]], groups)
        return self._none(*where, found["otherActive"])

    @staticmethod
    def _group_offer(target_ref, stream, group_id, link):
        return {"text": f"{wire.slot(target_ref, stream)} · {link}", "group": group_id}

    def _launch_offer(self):
        target_ref, stream = self.chosen["targetRef"], self.chosen["stream"] or ""
        return {"text": f"Start a new coordinator on {wire.slot(target_ref, stream)}", "targetRef": target_ref,
                "stream": stream}

    def _groups_changed(self, repository, groups):
        """The new choice from the records. A send still needs a fresh read of its lead."""
        offers = [self._group_offer(row["targetRef"], row["stream"], row["groupId"], row["link"])
                  for row in (inbox.source_of(repository.common, group) for group in groups)]
        if self.chosen["targetRef"] and not routes.slot_holder(
                groups, self.chosen["targetRef"], self.chosen["stream"] or ""):
            offers.append(self._launch_offer())
        return self._offer("groups_changed", "The coordinators of this repository have changed. Which one gets it?"
                           if offers else f"This coordinator is gone. {_ASK}", offers, groups)

    def _none(self, selected, repository, groups, others):
        if self.chosen["targetRef"] is None:
            probed = routes.probe_default(selected["projects"][0]["workspaceRoot"])
            if probed["outcome"] != "resolved":
                hints = [probed[name] for name in ("suggested", "local", "remote") if probed.get(name)]
                return self._offer(probed["outcome"], " ".join([_NO_DEFAULT[probed["outcome"]], *(
                    [f"Known names: {', '.join(hints)}."] if hints else []), _ASK]), groups=groups)
            self.chosen.update(targetRef="refs/heads/" + probed["branch"], stream="")
        held = routes.slot_holder(groups, self.chosen["targetRef"], self.chosen["stream"] or "")
        if held:
            return self._to_group(selected, repository, groups, held)
        listed = "".join(f" Another one works on {wire.slot(row['targetRef'], row['stream'])}." for row in others)
        return self._offer("none", f"No coordinator works on this.{listed} Confirm the new one or name another branch.",
                           [self._launch_offer()], groups)

    def _to_group(self, selected, repository, groups, group):
        reads, lead = host.Reads(self.args.read, SEND_AGE), group["leadThreadId"]
        state, reason, link = discovery.judge(group, Index([repository]), reads, selected["projects"])
        if state == discovery.MISSING:
            raise Stop(**host.evidence_required({lead: reason}))
        source = inbox.source_of(repository.common, group)
        if state != discovery.CANDIDATE:
            shown = wire.slot(source["targetRef"], source["stream"])
            self.chosen.update(targetRef=source["targetRef"], stream=source["stream"])
            return self._offer("slot_occupied", (
                f"{shown} belongs to a coordinator that takes no work now ({reason}): {source['link']}\n"
                "Name a new stream for this branch, or another branch."
            ), groups=groups, link=source["link"], reason=reason)
        try:
            session = guard.group_session(selected["projects"][0]["workspaceRoot"], group)
            autonomous = bool(session and session["enabled"])
        except guard.READ_ERRORS:
            autonomous = True       # `publish` keeps its questions in its own thread too.
        target = {**source, "link": link, "autonomous": autonomous}
        return self._order(target, lambda row, message: wire.send(
            lead, "kerrigan-request-", (row["id"], self.args.epoch), message))

    def _launch(self, selected, repository, groups):
        target_ref, stream = self.chosen["targetRef"], self.chosen["stream"] or ""
        branch, project, cwd = target_ref.removeprefix("refs/heads/"), selected["projectId"], selected["workspaceRoot"]
        if project is None:
            return self._ask_project([{**row, "environmentId": LOCAL} for row in selected["projects"]], groups)
        origin = routes._has_origin(cwd)
        if not origin and routes._git(cwd, "show-ref", "--verify", "--quiet", target_ref)[0] != 0:
            return self._offer("origin_missing", f"There is no local branch {branch}. {_ASK}", groups=groups)
        model = routes._handoff_model(cwd)
        target = {"repository": str(repository.common), "groupId": None, "project": project, "targetRef": target_ref,
                  "stream": stream, "lead": None, "link": None, "autonomous": False}
        return self._order(target, lambda row, message: routes.launch_call(
            project, branch, stream, model, guard.request_id("kerrigan-launch-", row["id"], self.args.epoch), message,
            origin=origin))

    def _order(self, target, call):
        """Store the exact host call before the agent makes it. One slot has at most one unfinished launch."""
        with self._change() as (state, row):
            slot = _slot(target)
            earlier = next((other for other in state[REQUESTS] if target["groupId"] is None and other["target"]
                            and other["state"] in (SENT, CLAIMED) and other["target"]["groupId"] is None
                            and _slot(other["target"]) == slot), None)
            if earlier:
                raise Stop("launch_pending", pending=store.label(state, earlier))
            label = store.label(state, row)
            message = wire.requirement(row["id"], label, self.args.epoch, row, target)
            row.update(state=SENT, epoch=self.args.epoch, hub=self.args.thread, run=self.talk.run, target=target,
                       link=target["link"], call=call(row, message))
            return _ready(label, row)


def _slot(target):
    return target["repository"], target["targetRef"], target["stream"].lower()


# ---- the receiver ----
def accept(args):
    if args.reply is not None:
        return replies.accept_reply(args)
    if args.local is not None:
        return replies.accept_local(args)
    repository = str(common("."))
    if args.request is not None:
        return _claim(args, repository)
    kind, _row = store.find(store.read(), args.done or args.failed)
    if kind == ITEMS:
        if args.failed:
            raise Stop("unknown_request")
        return replies.finish_item(args, repository, args.done)
    return _finish(args, repository)


@contextmanager
def _receiving(args, repository, target):
    """(state, the group in the slot or None) for the receiver of a request, kept from a takeover and a bootstrap."""
    if target and target["repository"] != repository or target and target["groupId"] and args.group not in (
            None, target["groupId"]):
        raise Stop("wrong_target")
    if target and target["groupId"]:
        with inbox.led(target["groupId"], args.lead) as group, store.change() as state:
            yield state, group
    elif target and groups_root(".").exists():
        with repo_groups_lock(".", write=False):
            group = find_group(".", target_ref=target["targetRef"], stream=target["stream"], strict=True)
            with store.change() as state:
                yield state, group if group and group.get("status", "active") == "active" else None
    else:
        with store.change() as state:
            yield state, None


def _claim(args, repository):
    talk, row = replies.Transcript(args.lead, args.own_read), store.by_id(store.read(), REQUESTS, args.request)
    target = row and row["target"]
    launched = bool(target and target["groupId"] is None)
    found = talk.ordered(wire.REQUEST, args.request, first=launched)
    if row is None and not found:
        found = talk.ordered(wire.REQUEST, args.request, first=True)
    with _receiving(args, repository, target) as (state, _group):
        row = store.by_id(state, REQUESTS, args.request)
        replies.check_message(state, talk, found, row, "unknown_request")
        label, outcome = store.label(state, row), "accepted"
        if row["state"] == CLAIMED and row["claimedBy"] == args.lead:
            outcome = "already_accepted"
        elif row["state"] != SENT:
            known = {store.DISMISSED, store.STALE_EPOCH, store.GROUP_CLOSED}
            raise Stop("not_lead" if row["reason"] == "lead_changed" else
                       row["reason"] if row["reason"] in known else "already_claimed", label=label)
        else:
            row.update(state=CLAIMED, claimedBy=args.lead, link=talk.head.get("link") or row["link"])
        return {"outcome": outcome, "label": label, "requestId": row["id"], "context": row["context"],
                "quotes": [quote["text"] for quote in row["quotes"]],
                **{name: target[name] for name in ("targetRef", "stream", "groupId")}}


def _finish(args, repository):
    """`--done` and `--failed` for a request."""
    name = args.done or args.failed
    require(not args.failed or args.reason is not None, "--failed needs --reason")
    reason = wire.text(args.reason, "--reason", 1000) if args.failed else None
    _kind, row = store.find(store.read(), name)
    with _receiving(args, repository, row["target"]) as (state, group):
        _kind, row = store.find(state, name)
        label, wanted = store.label(state, row), store.FAILED if args.failed else store.APPLIED
        if row["state"] in (CHOOSING, SENT):
            raise Stop("not_claimed", label=label)
        founded = group is not None and inbox.belongs(row, (repository, group["groupId"]), group)
        if founded and group["leadThreadId"] != args.lead:
            raise Stop("not_lead", label=label)
        if not founded and not (args.failed and row["claimedBy"] == args.lead):
            raise Stop("already_claimed" if args.failed else "not_leading_slot", label=label)
        new = row["state"] == CLAIMED
        if new:
            store.end(state, row, wanted, detail=reason, reported=not args.failed)
        elif row["reason"] != wanted:
            raise Stop(store.refusal(row), label=label)
        if not args.failed:
            return {"outcome": "done", "label": label}
        holder = state["registry"]
        if holder["status"] != store.ACTIVE:
            return {"outcome": "failed", "label": label}
        return {"outcome": "failed", "label": label, "hostCall": wire.doorbell(
            holder["threadId"], store.epoch(state), label, row["number"], row["rev"], wire.place(row["target"]),
            registry.doorbell_token(state, row["number"], row["rev"], new))}


# ---- dismiss ----
def _leads_slot(row):
    """Whether the bootstrap of a revoked launch came first, or None when the slot cannot be read.

    A bootstrap that runs now is waited for.
    """
    target = row["target"]
    registry.pass_lock(Path(target["repository"], GROUPS_DIR_NAME, "groups.lock"))
    try:
        group = inbox.slot_group(target)
    except FileNotFoundError:
        return False
    except guard.READ_ERRORS:
        return None
    return group is not None and inbox.belongs(row, (target["repository"], group["groupId"]), group)


def dismiss(args):
    state, quotes = registry.fence(store.read(), args), wire.quotes(args.quotes)
    _kind, row = store.find(state, args.item)
    talk = None
    if row["reason"] != store.DISMISSED:
        talk = None if row["endedAt"] else replies.Transcript(args.thread, args.own_read)
        said = talk and replies.Statement(talk, quotes)
        with store.change() as state:
            registry.fence(state, args)
            kind, row = store.find(state, args.item)
            if row["endedAt"]:
                raise Stop("closed", label=store.label(state, row), reason=row["reason"])
            store.end(state, row, store.DISMISSED, detail=" / ".join(quote["text"] for quote in said.rows),
                      unconfirmed=row["state"] == CLAIMED)
    revoked = "target" in row and store.is_revoked(row)
    leads = revoked and _leads_slot(row)
    with store.change() as state:
        registry.fence(state, args)
        kind, row = store.find(state, args.item)
        if revoked:
            row.update(reason=store.APPLIED if leads else store.DISMISSED, unconfirmed=leads is None)
        return {"outcome": row["reason"], "label": store.label(state, row), "unconfirmed": row["unconfirmed"],
                "link": row["link"] if kind == REQUESTS else row["source"]["link"],
                **inbox.tell(state, kind, row, talk)}
