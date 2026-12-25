"""The shared background group and pure builders of T3 host calls."""

# Released installations share this group. Its ID must never change.
BACKGROUND_GROUP = {
    "id": "b7c1e0a4-5d3f-4c92-8e16-2f9a7d60c3b8",
    "name": "Background · Dispatchers & Workers",
    "icon": {"kind": "lucide", "name": "layers", "color": "gray"},
}
LOCAL = "local"


def _call(tool, action, thread, environment, **extra):
    args = {"action": action, "threadId": thread, **extra}
    if environment != LOCAL:
        args["environmentId"] = environment
    return {"tool": tool, "args": args}


def group(thread, environment=LOCAL):
    definition = {**BACKGROUND_GROUP, "icon": dict(BACKGROUND_GROUP["icon"])}
    return _call("t3_thread_group", "group", thread, environment, group=definition)


def ungroup(thread, environment=LOCAL):
    return _call("t3_thread_group", "ungroup", thread, environment)


def organize(action, thread, environment=LOCAL):
    return _call("t3_thread_organize", action, thread, environment)


def organize_self(action):
    # Without a thread ID the host acts on the caller.
    return {"tool": "t3_thread_organize", "args": {"action": action}}


def settle_self():
    # The host settles the caller when its turn ends.
    return organize_self("settle")
