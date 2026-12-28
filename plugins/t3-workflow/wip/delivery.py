"""One registry change with its allocation pass, and everything that leaves the locks afterwards.

A wake is created with its offer in one commit. It is sent only after all locks are released, through the transport of
`communication` and its kill switches. Whatever is not acknowledged stays a debt that `wip recover` replays.
"""
import shlex

from communication import transport
from communication.contracts import digest, encode
from policy.preferences import read_wip_limits

from . import allocator, code_of, origins, storage

TAGS = {"offer": "T3_WIP_WAKE_V1", "attention": "T3_WIP_ATTENTION_V1"}
PROMPT = """This is the Yoyo WIP recovery schedule {arm}. Make no decision, and send no message to a Worker.

1. Find the folder `t3-branch-dispatcher` in `~/.agents/skills`, or in `~/.claude/skills`, and resolve the link. The plugin is \
two folders above it. Run `python3 -B <plugin>/scripts/t3-flow.py wip recover --arm {arm} --json`.
2. Execute only the returned `actions`, in order:
   - `deliver_wake`: execute its `hostCall` unchanged, then its `ackCommand`.
   - `read_thread`: read that thread with `t3_thread_read` (`maxCharsPerItem: 20000`, `runLimit: 50`, all pages back to the \
start). Save one JSON object with `environmentId`, `threadId`, `pages` and `idle`, or with `environmentId`, `threadId` and the \
host's `error` object. `pages` is the array of `{{"requestedCursor", "page"}}` objects, newest first. `idle` is true only \
without an active run and a pending request. Run its `observeCommand` with the path of that file.
   - `delete_schedules`: list the scheduled tasks of this project and delete each one whose title has `titleContains`.
3. If the answer of an `observeCommand` has a `wip` key, execute its wakes in the same way.
4. Settle this thread and end the turn."""


# ---- the recovery registration in an answer ----
def schedule_call(arm_id):
    return {"tool": "schedule_task", "args": {
        "title": f"Yoyo WIP recovery {arm_id}", "prompt": PROMPT.format(arm=arm_id), "bindToCurrentThread": False,
        "freshSession": True, "schedule": {"type": "interval", "everyMs": allocator.TICK_SECONDS * 1000},
        "clientRequestId": f"wip-recovery-{arm_id}"}}


def recovery(registry, now, *, calls=False):
    """The registration. `calls` adds the schedule call while no agent has confirmed it."""
    if registry is None:
        return {"state": allocator.IDLE, "armId": None}
    state, arm_id = allocator.registration(registry, now), registry["recovery"]["armId"]
    answer = {"state": state, "armId": arm_id}
    if state == allocator.UNAVAILABLE:
        answer["warning"] = "wake_recovery_unavailable"
    if calls and state == allocator.ARMING:
        answer.update(hostCall=schedule_call(arm_id),
                      armCommand=f"{transport.flow_cli_prefix()} wip arm --arm {shlex.quote(arm_id)}")
    return answer


# ---- wakes ----
def _target(wake, group):
    """(kind, reason, thread, group record) of a wake now, or None when nobody has authority any more."""
    origin, kind, reason = wake["origin"], wake["kind"], wake["reason"]
    if origin["groupId"] is None:
        return kind, reason, origin["scope"]
    if not origins.is_open(group):
        return None
    dispatcher = group.get("activeDispatcherThreadId")
    if kind == "offer" and not dispatcher:
        # Without a Dispatcher nobody can take the wake, so it goes to the lead at once.
        return "attention", "wake_undelivered", group.get("leadThreadId")
    return kind, reason, dispatcher if kind == "offer" else group.get("leadThreadId")


def _message(wake, kind, reason, work, dispatcher):
    origin = wake["origin"]
    fields = {"groupId": origin["groupId"], "coordinator": None if origin["groupId"] else origin["scope"],
              "taskId": origin["taskId"]}
    if kind == "offer":
        fields.update(offerId=wake["offerId"], ticketId=wake["ticketId"], stage=work["stage"],
                      commandId=work["ref"]["commandId"])
    else:
        fields.update(reason=reason, dispatcherThreadId=dispatcher, ticketId=wake["ticketId"],
                      admissionId=wake["admissionId"])
    return TAGS[kind] + "\n" + encode(fields)


def render(registry, wake):
    """(answer fields, group record) of an unacknowledged wake, or None for one that needs no delivery."""
    group = origins.group(wake["origin"]) if wake["origin"]["groupId"] else None
    target = _target(wake, group)
    if target is None or not target[2] or wake["ackedBy"] == target[2]:
        return None
    kind, reason, thread = target
    work = next((row for rows, name in ((registry["tickets"], "ticketId"), (registry["leases"], "admissionId"))
                 for row in rows if wake[name] and row[name] == wake[name]), None)
    if work is None:
        return None
    # Stable for one wake and target, so a replay is dropped by the host.
    request = f"wip-wake-{wake['wakeId']}-{digest(thread)[:12]}"
    message = _message(wake, kind, reason, work, (group or {}).get("activeDispatcherThreadId"))
    return {"wakeId": wake["wakeId"], "kind": kind, "targetThreadId": thread, "status": "fallback_host_call",
            "hostCall": {"tool": "t3_thread_send", "args": {"threadId": thread, "mode": "queue", "freshContext": False,
                                                            "clientRequestId": request, "message": message}},
            "ackCommand": f"{transport.flow_cli_prefix()} wip ack-wake --wake {shlex.quote(wake['wakeId'])} "
                          f"--target {shlex.quote(thread)}"}, group


def acknowledge(wake_id, target):
    with storage.transaction() as registry:
        if registry is not None:
            allocator.acknowledge(registry, wake_id, target)
            allocator.end_wait(registry)


def send(registry, wakes, *, no_send=False):
    """Try to deliver these wakes, and return them as answers."""
    found = []
    for wake in wakes:
        rendered = render(registry, wake)
        if rendered is None:
            continue
        answer, group = rendered
        enabled = transport.resolve_auto_deliver(group, no_send=no_send)[0]
        carrier = transport.probe_transport() if enabled else {"available": False}
        if carrier["available"] and transport.send_via_transport(carrier, answer["hostCall"]["args"])[0]:
            answer["status"] = "delivered"
            try:
                acknowledge(answer["wakeId"], answer["targetThreadId"])
            except (ValueError, OSError):
                pass  # It stays a debt. The replay has the same request ID.
        found.append(answer)
    return found


class Note:
    """The scheduler side of one command: its changes, and the key `wip` of its answer."""

    def __init__(self, *, no_send=False):
        self.no_send, self.wakes, self.debt = no_send, [], None

    def update(self, change, *, create=False, claim=None):
        """Run `change(registry, now)` and an allocation pass in one commit.

        A change that returns None had nothing to do and starts no pass. `claim(registry, limits, now, result)` runs the
        pass itself. Without it an invalid preference does not undo a release, it only delays the pass.
        """
        with storage.transaction(create=create) as registry:
            if registry is None:
                return None
            now, known = storage.now(), {row["wakeId"] for row in registry["wakes"]}
            result = change(registry, now)
            if result is None:
                return None
            if claim:
                result = claim(registry, read_wip_limits(), now, result)
            else:
                try:
                    allocator.allocate(registry, read_wip_limits(), now)
                except (ValueError, OSError) as exc:
                    self.debt = code_of(exc)
            created = [row["wakeId"] for row in registry["wakes"] if row["wakeId"] not in known]
            if created:
                allocator.ensure_arm(registry, now)
            allocator.end_wait(registry)
        self.wakes += created
        return result

    def attempt(self, step, *args, **kwargs):
        """A step after a committed result. Its failure is a debt and never fails the command."""
        try:
            return step(*args, **kwargs)
        except (ValueError, OSError) as exc:
            self.debt = code_of(exc)
            return None

    def answer(self):
        """The value of the key `wip`, or None."""
        found = {}
        if self.wakes:
            reading = storage.snapshot()
            if reading.registry:
                wanted = [row for row in reading.registry["wakes"] if row["wakeId"] in self.wakes]
                wakes = send(reading.registry, wanted, no_send=self.no_send)
                if wakes:
                    found.update(wakes=wakes, recovery=recovery(reading.registry, storage.now(), calls=True))
        if self.debt:
            found["debt"] = self.debt
        return found or None

    def attach(self, answer):
        found = self.attempt(self.answer)
        if self.debt and found is None:
            found = {"debt": self.debt}
        if found and isinstance(answer, dict):
            answer["wip"] = found
        return answer
