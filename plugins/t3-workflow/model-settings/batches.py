"""Resolve model preferences once at a dispatch boundary, never once per slot."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

import bridge
from settings import WORKFLOW, Settings, catalog, digest, normalize, read


def context(args):
    """Only explicit pins survive a new batch. Old cards contained derived defaults too."""
    repo = bridge.repo_root(args.repo)
    state = read(Path(args.workflow)) if getattr(args, "workflow", None) else {}
    meta = state.get("taskMeta", {})
    card = meta.get("modelConfig", state)
    route = card.get("_routing", {})
    if not isinstance(route, dict):
        raise ValueError("任务模型范围格式无效。")
    thread = route.get("thread") or meta.get("coordinatorThreadId") or args.thread
    task = route.get("task") or args.task or meta.get("taskThreadId", "")
    if route and (not route.get("thread") or not route.get("task") or route.get("version") != 1):
        raise ValueError("任务卡的模型范围无效。")
    if route and meta.get("coordinatorThreadId") and meta["coordinatorThreadId"] != thread:
        raise ValueError("任务卡与统筹线程不匹配。")
    settings = Settings(repo, thread, task, getattr(args, "scope", "global"))
    if route and route.get("project") != settings.keys["project"]:
        raise ValueError("模型配置属于另一个项目。")
    pins = normalize(route.get("pins", {}))
    if getattr(args, "override", None):
        pins.update(normalize(read(Path(args.override))))
    return settings, pins


def native_config(kind, script, settings, pins, extra):
    data = settings.load()
    project = ".t3-tri-plan.json" if kind == "plan" else ".t3-cr-loop.json"
    ignore = "--ignore-project-config" in extra
    if (settings.repo / project).is_file() and data["global"]:
        ignore = bridge.project_ignored(kind, script, settings.repo, extra)
    roles = settings.overrides(ignore, kind, data)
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


def targets_for(args, settings, pins, roles, caps):
    kind = next((k for k, fields in bridge.FIELDS.items() if roles[0] in fields), None)
    models = catalog(caps)
    if kind:
        if not args.script or len(roles) != 1:
            raise ValueError("每次规划或审查派发需要一个角色和对应的原生脚本。")
        extra = args.args[1:] if args.args[:1] == ["--"] else args.args
        if "--capabilities" in extra:
            raise ValueError("请只在 -- 之前指定模型目录。")
        result = native_config(kind, args.script, settings, pins,
                               ["--capabilities", args.capabilities, *extra])
        if result.returncode:
            raise ValueError(result.stdout.strip() or "原生模型解析失败。")
        slots = native_members(kind, roles[0], result.stdout)
    else:
        if args.args or args.script or not set(roles) <= WORKFLOW.keys():
            raise ValueError("工作流角色或参数无效。")
        # Read one coherent version, even when Blue and Red are launched in parallel.
        selected = WORKFLOW.copy()
        for layer in settings.layers(settings.load()).values():
            selected.update(layer)
        selected.update(pins)
        if args.complex and "RED" not in pins:
            selected["RED"] = selected["RED_LOGIC"]
        values = normalize({role: selected[role] for role in roles}, models)
        slots = [dict(providerInstanceId=m["provider"], model=m["model"],
                      effortKey=m["effortKey"], effort=m["effort"]) for m in values.values()]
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


def batch(args, settings, pins):
    if not settings.thread or not settings.task or not args.id.strip():
        raise ValueError("派发需要统筹线程、任务和批次标识。")
    roles = args.roles.split(",")
    if not all(roles) or len(roles) != len(set(roles)):
        raise ValueError("派发角色为空或重复。")
    caps = read(Path(args.capabilities))
    root = settings.path.parent / "model-batches" / settings.keys["project"]
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / (digest([settings.keys["task"], args.id]) + ".json")
    if path.is_symlink():
        raise ValueError("批次记录不能是符号链接。")
    if not path.exists():
        targets = targets_for(args, settings, pins, roles, caps)
        receipt = dict(version=1, batch=args.id, roles=roles, targets=targets,
                       selectedAt=datetime.now(timezone.utc).isoformat())
        if "HOST" in roles:
            host = targets[roles.index("HOST")]
            receipt["modelConfig"] = {
                "HOST": dict(provider=host["providerInstanceId"], model=host["model"],
                             effort=host["effort"], effortKey=host["effortKey"]),
                "_routing": dict(version=1, project=settings.keys["project"], thread=settings.thread,
                                 task=settings.task, pins=pins),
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
    for slot in saved["targets"]:
        model = available.get((slot["providerInstanceId"], slot["model"]))
        if not model or slot["effort"] not in (model["efforts"] or [""]) or slot["effortKey"] != model["effortKey"]:
            raise ValueError(f"批次模型 {slot['providerInstanceId']}/{slot['model']} 或推理强度不可用。")
    return {**saved, "receipt": str(path)}
