"""Resolve model preferences once at a dispatch boundary, never once per slot."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

import bridge
import profiles
from settings import WORKFLOW, Settings, catalog, digest, normalize, read, supported


def _scope(args, repo=None):
    """Resolve scope and pins together so they always come from the same card."""
    env_thread = os.getenv("T3_MODEL_THREAD", "")
    thread = args.thread if args.thread is not None else env_thread
    task = args.task
    if task is None:
        task = os.getenv("T3_MODEL_TASK", "") if thread == env_thread else ""
    if not hasattr(args, "workflow"):
        return thread, task, {}

    workflow = args.workflow or os.getenv("T3_MODEL_WORKFLOW") or os.getenv("T3_MODEL_SNAPSHOT")
    if not workflow:
        return thread, task, {}
    state = read(Path(workflow))
    meta = state.get("taskMeta", {})
    card = meta.get("modelConfig", state)
    route = card.get("_routing", {})
    if not isinstance(route, dict):
        raise ValueError("任务模型范围格式无效。")
    card_thread = route.get("thread") or meta.get("coordinatorThreadId")
    card_task = route.get("task")
    if route and (not route.get("thread") or not route.get("task") or route.get("version") != 1):
        raise ValueError("任务卡的模型范围无效。")

    # Explicit cards supply their own scope. An inherited card may be stale
    # after the coordinator has moved on to a different task/repo in the same shell.
    if args.workflow:
        thread = args.thread or card_thread or thread
        task = args.task or card_task or (task if thread == env_thread else "")
    if ((card_thread and thread and thread != card_thread)
            or (card_task and task and task != card_task)):
        if args.workflow or not (args.thread and args.task):
            raise ValueError("任务标识与任务卡不匹配，请核对 --workflow、--thread 和 --task。")
        # Discard all of the old card, including its pins and receipt identity.
        return args.thread, args.task, {}

    if route and meta.get("coordinatorThreadId"):
        if route.get("groupId"):
            # Grouped tasks bind _routing.thread to immutable groupScopeId while
            # coordinatorThreadId stays frozen to the launching Dispatcher (I-2).
            import sys
            plugin_root = str(Path(__file__).resolve().parent.parent)
            if plugin_root not in sys.path:
                sys.path.insert(0, plugin_root)
            from communication.groups import verify_task_identity
            verify_task_identity(repo or bridge.repo_root(args.repo), meta, card_task)
        elif meta["coordinatorThreadId"] != card_thread:
            raise ValueError("任务卡与统筹线程不匹配。")

    return card_thread or thread, card_task or task or meta.get("taskThreadId", ""), route


def context(args):
    repo = bridge.repo_root(args.repo)
    thread, task, route = _scope(args, repo=repo)
    settings = Settings(repo, thread, task, getattr(args, "scope", "global"))
    if route and route.get("project") != settings.keys["project"]:
        raise ValueError("模型配置属于另一个项目。")
    # Propagate groupId from --workflow when --group was not explicitly passed (I-2).
    if route and route.get("groupId"):
        explicit_group = getattr(args, "group", None)
        if explicit_group and explicit_group != route["groupId"]:
            raise ValueError("项目组标识与任务卡不匹配，请核对 --group 和 --workflow。")
        settings.group_id = route["groupId"]
    else:
        settings.group_id = getattr(args, "group", None) or None
    pins = normalize(route.get("pins", {}))
    if getattr(args, "override", None):
        pins.update(normalize(read(Path(args.override))))
    return settings, pins


def native_pins(kind, extra):
    # Native model flags take precedence over any unavailable recommendation.
    # Only flags parsed as flags count. A task ID that looks like one is data.
    prefix = kind.upper()
    reviewer, council = prefix + "_REVIEWER", prefix + "_COUNCIL"
    assignments = {"--single": (reviewer, council), "--override-model": (reviewer,),
                   "--override-council": (council,), "--override-judge": ("JUDGE",),
                   "--override-designers": ("DESIGNERS",)}
    pinned = set()
    args = iter(extra)
    for flag in args:
        if flag in ("--ignore-project-config", "--use-project-config", "--allow-non-tri"):
            continue
        if next(args, None):
            pinned.update(assignments.get(flag, ()))
    return pinned


def native_config(kind, script, settings, pins, extra, wanted=None):
    data = settings.load()
    project = ".t3-tri-plan.json" if kind == "plan" else ".t3-cr-loop.json"
    ignore = "--ignore-project-config" in extra
    if (settings.repo / project).is_file() and data["global"]:
        ignore = bridge.project_ignored(kind, script, settings.repo, extra)
    if data.get("profiles") and not settings.models and "--capabilities" in extra:
        index = extra.index("--capabilities") + 1
        if index < len(extra):
            settings.models = catalog(read(Path(extra[index])))
    roles = settings.overrides(ignore, kind, data, set(pins) | native_pins(kind, extra), wanted)
    return bridge.resolve(kind, script, settings.repo, {**roles, **pins}, extra)


def native_members(kind, role, output):
    fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if (fields.get("CONFIG_VALID") != "1" or fields.get("CONFIGURED") != "1"
            or fields.get("NEEDS_PROVIDER_AUTH") != "0"):
        raise ValueError("请先完成模型配置或授权。 " + fields.get("UNAUTHORIZED_PROVIDERS", ""))
    if kind == "plan":
        config = json.loads(fields["EFFECTIVE_JSON"])
        entry = config[bridge.FIELDS[kind][role]]
        return entry["members"] if role in ("DESIGNERS", "PLAN_COUNCIL") else [entry]
    if role == "CR_REVIEWER":
        return [dict(providerInstanceId=fields["DEFAULT_PROVIDER"], model=fields["DEFAULT_MODEL"],
                     effortKey=fields["DEFAULT_EFFORT_KEY"], effort=fields["DEFAULT_EFFORT"])]
    result = []
    for i in range(1, int(fields["COUNCIL_COUNT"]) + 1):
        pid, model, key, effort, _ = fields[f"COUNCIL_SLOT_{i}"].split("|", 4)
        result.append(dict(providerInstanceId=pid, model=model, effortKey=key, effort=effort))
    return result


def source_role(role, args, pins):
    return "RED_LOGIC" if role == "RED" and args.complex and role not in pins else role


def _assert_distinct_ui_pair(values):
    if {"UI_A", "UI_B"} <= set(values):
        a, b = values["UI_A"], values["UI_B"]
        if (a["provider"], a["model"]) == (b["provider"], b["model"]):
            raise ValueError("UI_A 和 UI_B 解析为同一模型，已暂停派发。请在模型设置中为两者指定不同模型。")


def targets_for(args, settings, pins, roles, caps):
    kind = next((k for k, fields in bridge.FIELDS.items() if roles[0] in fields), None)
    models = settings.models = catalog(caps)
    if kind:
        if not args.script or len(roles) != 1:
            raise ValueError("每次规划或审查派发需要一个角色和对应的原生脚本。")
        extra = args.args[1:] if args.args[:1] == ["--"] else args.args
        if "--capabilities" in extra:
            raise ValueError("请只在 -- 之前指定模型目录。")
        result = native_config(kind, args.script, settings, pins,
                               ["--capabilities", args.capabilities, *extra], roles)
        if result.returncode:
            raise ValueError(result.stdout.strip() or "原生模型解析失败。")
        slots = native_members(kind, roles[0], result.stdout)
    else:
        if args.args or args.script or not set(roles) <= WORKFLOW.keys():
            raise ValueError("工作流角色或参数无效。")
        # Read one coherent version, even when Blue and Red are launched in parallel.
        actual = [source_role(role, args, pins) for role in roles]

        def _validate_merged(resolved):
            candidate = WORKFLOW.copy()
            candidate.update(resolved)
            candidate.update(pins)
            vals = normalize({role: candidate[role] for role in actual}, models)
            _assert_distinct_ui_pair(vals)

        selected = WORKFLOW.copy()
        selected.update(settings.overrides(True, kind="workflow", pins=pins, wanted=set(actual),
                                           validator=_validate_merged if {"UI_A", "UI_B"} <= set(actual) else None))
        selected.update(pins)
        values = normalize({role: selected[role] for role in actual}, models)
        _assert_distinct_ui_pair(values)
        slots = [dict(providerInstanceId=m["provider"], model=m["model"],
                      effortKey=m["effortKey"], effort=m["effort"]) for m in (values[r] for r in actual)]
    drivers = {p["providerInstanceId"]: p.get("driverKind") or p["providerInstanceId"]
               for p in caps["providers"]}
    targets = []
    for i, slot in enumerate(slots):
        key, effort = slot.get("effortKey") or "", slot.get("effort") or ""
        pid = slot["providerInstanceId"]
        targets.append(dict(role=roles[i] if not kind else roles[0],
                            providerInstanceId=pid, driverKind=drivers[pid], model=slot["model"],
                            effortKey=key, effort=effort, options={key: effort} if key and effort else {}))
    return targets


def receipt_path(settings, batch_id):
    root = settings.path.parent / "model-batches" / settings.keys["project"]
    return root / (digest([settings.keys["task"], batch_id]) + ".json")


def role_selection(receipt, role):
    """Translate a single-slot panel target (HOST or DISPATCHER) into T3's launch/configure shape."""
    slot = receipt["targets"][receipt["roles"].index(role)]
    return dict(instanceId=slot["providerInstanceId"], model=slot["model"], options=slot["options"])


def host_selection(receipt):
    """Translate the panel target into T3's launch/configure shape."""
    return role_selection(receipt, "HOST")


def recommended_routes(receipt, available, settings):
    # A frozen model is never re-ranked. Reconfirm that the exact route is
    # still included and authorized before returning it to a retrying worker.
    roles = {role for group in receipt["recommendationVersions"].values() for role in group}
    models = profiles.checked_catalog(available, settings.load(), roles)
    routes = {role: [] for role in roles}
    for slot in receipt["targets"]:
        role = receipt.get("redRole", "RED") if slot["role"] == "RED" else slot["role"]
        if role not in roles:
            continue
        model = models[slot["providerInstanceId"], slot["model"]]
        if model["access"] != "subscribed" or role in model["unauthorizedRoles"]:
            raise ValueError(f"{role} 已暂停，请核实原模型订阅及授权。")
        routes[role].append(profiles.identity(model))
    if not all(routes.values()):
        raise ValueError("推荐批次角色与回执不匹配。")
    return routes


def validate_targets(receipt, available):
    by_role = {}
    for slot in receipt["targets"]:
        model = available.get((slot["providerInstanceId"], slot["model"]))
        role = receipt.get("redRole", "RED") if slot["role"] == "RED" else slot["role"]
        if (not supported(model, role) or slot["effort"] not in (model["efforts"] or [""])
                or slot["effortKey"] != model["effortKey"]):
            raise ValueError(f"批次模型 {slot['providerInstanceId']}/{slot['model']} 或推理强度不可用。")
        by_role[role] = dict(provider=slot["providerInstanceId"], model=slot["model"])
    if {"UI_A", "UI_B"} <= set(by_role):
        _assert_distinct_ui_pair(by_role)


def batch(args, settings, pins):
    if not settings.thread or not settings.task or not args.id.strip():
        raise ValueError("派发需要统筹线程、任务和批次标识。")
    roles = args.roles.split(",")
    if not all(roles) or len(roles) != len(set(roles)):
        raise ValueError("派发角色为空或重复。")
    caps = read(Path(args.capabilities))
    path = receipt_path(settings, args.id)
    root = path.parent
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("批次记录不能是符号链接。")
    if not path.exists():
        targets = targets_for(args, settings, pins, roles, caps)
        receipt = dict(version=1, batch=args.id, roles=roles, targets=targets,
                       selectedAt=datetime.now(timezone.utc).isoformat())
        if "RED" in roles and source_role("RED", args, pins) == "RED_LOGIC":
            receipt["redRole"] = "RED_LOGIC"
        validate_targets(receipt, settings.models)
        if settings.profile_info["versions"]:
            receipt["recommendationVersions"] = settings.profile_info["versions"]
            receipt["recommendationRoutes"] = recommended_routes(receipt, settings.models, settings)
        if "HOST" in roles:
            host = targets[roles.index("HOST")]
            routing_meta = dict(version=1, project=settings.keys["project"], thread=settings.thread,
                                task=settings.task, pins=pins)
            group_id = getattr(settings, "group_id", None) or getattr(args, "group", None)
            if group_id:
                routing_meta["groupId"] = group_id
            receipt["modelConfig"] = {
                "HOST": dict(provider=host["providerInstanceId"], model=host["model"],
                             effort=host["effort"], effortKey=host["effortKey"]),
                "_routing": routing_meta,
            }
        # Competing launches of the same batch must both return the first complete record.
        with tempfile.NamedTemporaryFile(mode="w", dir=root, encoding="utf-8") as tmp:
            json.dump(receipt, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    saved = read(path)
    if saved["batch"] != args.id or saved["roles"] != roles or not saved["targets"]:
        raise ValueError("该批次已分配给另一组角色，请核对批次标识。")
    available = catalog(caps)
    validate_targets(saved, available)
    if saved.get("recommendationVersions"):
        expected = recommended_routes(saved, available, settings)
        if expected != saved.get("recommendationRoutes"):
            raise ValueError("推荐批次模型版本或能力已变化，已暂停。请核对后创建新批次。")
    result = {**saved, "receipt": str(path)}
    if "HOST" in roles:
        result["modelSelection"] = host_selection(saved)
    elif "DISPATCHER" in roles:
        result["modelSelection"] = role_selection(saved, "DISPATCHER")
    return result
