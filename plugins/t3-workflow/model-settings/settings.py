"""Local model preferences. Existing plan/CR settings remain owned by their plugins."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

SCOPES = ("global", "project", "thread", "task")
GROUPS = {"DESIGNERS", "PLAN_COUNCIL", "CR_COUNCIL"}
EFFORTS = ("reasoningEffort", "thought_level", "effort")
SAFE_ID = re.compile(r"[\w.][\w./+-]*")


class SettingsError(ValueError):
    """User-facing validation failure. The CLI keeps its original Chinese text."""
    def __init__(self, zh, en):
        super().__init__(zh)
        self.en = en


class Conflict(SettingsError):
    pass


def member(provider, model, effort="high"):
    return dict(provider=provider, model=model, effort=effort,
                effortKey={"codex": "reasoningEffort", "claudeAgent": "effort",
                           "antigravity": "thought_level"}[provider])


NEON = member("antigravity", "gemini-4-neon")
OPUS = member("claudeAgent", "claude-opus-5-5")
SOL = member("codex", "gpt-6.2-sol")
WORKFLOW = dict(HANDOFF=NEON, HOST=NEON, UI_A=NEON, UI_B=OPUS,
                BLUE=OPUS, RED=member("antigravity", "gemini-4-hydrogen"),
                RED_LOGIC=SOL, ARBITER=SOL)
DEFAULTS = dict(WORKFLOW, DESIGNERS=[NEON, OPUS, SOL], JUDGE=SOL,
                PLAN_REVIEWER=SOL, PLAN_COUNCIL=[NEON, OPUS, SOL],
                CR_REVIEWER=member("codex", "gpt-6.2-sol", "medium"),
                CR_COUNCIL=[NEON, OPUS, SOL])


def catalog(caps):
    models = {}
    for provider in caps["providers"]:
        pid = provider["providerInstanceId"]
        if not provider.get("canRunChildTask") or (
                pid != caps.get("inheritedProviderInstanceId")
                and not provider.get("canRunCrossProviderChildTask", True)):
            continue
        for model in provider["models"]:
            mid = model["id"]
            if not SAFE_ID.fullmatch(pid) or "/" in pid or not SAFE_ID.fullmatch(mid):
                continue
            option = next((o for o in model.get("options") or [] if o["id"] in EFFORTS), {})
            values = [v for v in option.get("values", []) if isinstance(v, str)]
            default = option.get("default")
            models[pid, mid] = dict(provider=pid, model=mid, label=model.get("label") or mid,
                                    efforts=values, effortKey=option.get("id", ""),
                                    defaultEffort=default if default in values else next(iter(values), ""))
    if not models:
        raise ValueError("T3 未返回可用模型，请检查服务商连接并重新打开面板。")
    return models


def normalize(roles, models=None):
    if not isinstance(roles, dict) or roles.keys() - DEFAULTS.keys():
        raise SettingsError("包含未知的模型角色。", "Unknown model role.")

    def one(item):
        if not isinstance(item, dict):
            raise SettingsError("模型配置格式无效。", "Invalid model configuration.")
        pid, mid, effort = (item.get(k, "") for k in ("provider", "model", "effort"))
        if (not all(isinstance(s, str) for s in (pid, mid, effort))
                or not SAFE_ID.fullmatch(pid) or "/" in pid or not SAFE_ID.fullmatch(mid)
                or (effort and not SAFE_ID.fullmatch(effort))):
            raise SettingsError("模型或推理强度格式无效。", "Invalid model or reasoning effort format.")
        key = item.get("effortKey", "")
        if models is not None:
            spec = models.get((pid, mid))
            if not spec or effort not in (spec["efforts"] or [""]):
                raise SettingsError(f"{pid} / {mid} 的模型或推理强度不可用，请重新选择。",
                                    f"Choose an available model and reasoning effort for {pid} / {mid}.")
            key = spec["effortKey"]
        if key not in ("", *EFFORTS) or (effort and not key):
            raise SettingsError(f"{pid} / {mid} 的推理参数无效。",
                                f"Invalid reasoning effort option for {pid} / {mid}.")
        return dict(provider=pid, model=mid, effort=effort, effortKey=key)

    result = {}
    for role, value in roles.items():
        if role not in GROUPS:
            result[role] = one(value)
            continue
        if not isinstance(value, list) or not 1 <= len(value) <= 8:
            raise SettingsError("评审组应包含 1 至 8 个模型。", "Select 1 to 8 models for the review group.")
        if role == "DESIGNERS" and len(value) != 3:
            raise SettingsError("三方规划需要 3 个不同的模型。", "Tri-Plan requires 3 distinct models.")
        group = [one(item) for item in value]
        if len({(m["provider"], m["model"]) for m in group}) != len(group):
            raise SettingsError("同组内不能重复选择同一服务商的同一模型。",
                                "Choose each provider and model combination only once per group.")
        result[role] = group
    return result


def read(path, fallback=None):
    try:
        with path.open(encoding="utf-8") as f:
            value = json.load(f)
    except FileNotFoundError:
        if fallback is None:
            raise
        return fallback
    if not isinstance(value, dict):
        raise SettingsError(f"{path.name} 应为 JSON 对象。", f"{path.name} must contain a JSON object.")
    return value


def legacy(repo, kind=None):
    user, project = {}, {}
    for plugin, council, reviewers, prefix in (
        ("t3-tri-plan", "reviewCouncil", "members", "PLAN"),
        ("t3-cr-loop", "council", "reviewers", "CR"),
    ):
        if kind and prefix.lower() != kind:
            continue
        env = plugin.replace("-", "_").upper() + "_CONFIG"
        path = Path(os.getenv(env) or Path.home() / ".config" / plugin / "config.json")
        sources = [(user, path), (project, repo / f".{plugin}.json")]
        for dest, source in sources:
            cfg = read(source, {})
            def spec(s, group=None):
                effort = (group["unifiedEffort"] if group and group.get("effortMode") == "unified"
                          else s.get("effort", ""))
                return dict(provider=s["providerInstanceId"], model=s["model"],
                            effort=effort, effortKey=s.get("effortKey", ""))
            if cfg.get("defaultReviewer"):
                dest[prefix + "_REVIEWER"] = spec(cfg["defaultReviewer"])
            if cfg.get(council):
                group = cfg[council]
                dest[prefix + "_COUNCIL"] = [spec(s, group) for s in group[reviewers]]
            if prefix == "PLAN":
                if cfg.get("designers"):
                    group = cfg["designers"]
                    dest["DESIGNERS"] = [spec(s, group) for s in group["members"]]
                if cfg.get("judge"):
                    dest["JUDGE"] = spec(cfg["judge"])
    if "JUDGE" not in user:
        if "PLAN_REVIEWER" in user:
            user["JUDGE"] = user["PLAN_REVIEWER"]
        if "PLAN_REVIEWER" in project:
            project.setdefault("JUDGE", project["PLAN_REVIEWER"])
    return {"global": {**DEFAULTS, **user}, "project": project, "nativeRoles": sorted(user)}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def identify(repo):
    if not repo.is_dir():
        return None
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                            text=True, capture_output=True, timeout=5,
                            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    return str((repo / result.stdout.strip()).resolve() if not result.returncode else repo)


class Settings:
    def __init__(self, repo, thread="", task="", scope=None, models=None):
        self.path = Path.home() / ".config/t3-workflow/model-settings.json"
        self.repo = Path(repo).expanduser().resolve()
        identity = identify(self.repo)
        # A task belongs to one coordinator. Never persist a key that batch
        # dispatch cannot look up, even if a client submits an incomplete scope.
        if not identity or not thread:
            task = ""
        self.keys = {"project": digest(identity) if identity else "",
                     "thread": digest([identity, thread]) if identity and thread else "",
                     "task": digest([identity, thread, task]) if identity and task else ""}
        self.thread, self.task, self.models = thread, task, models
        self.scope = scope or ("task" if task else "thread" if thread else "project")
        if not self.keys.get(self.scope, self.scope == "global"):
            raise ValueError("此范围缺少项目、统筹线程或任务标识。")

    def load(self):
        empty = {"version": 1, "global": {}, "projects": {}, "threads": {}, "tasks": {}, "presets": {}}
        if self.path.is_symlink():
            raise SettingsError("配置文件不能是符号链接。", "The settings file cannot be a symbolic link.")
        data = read(self.path, empty)
        if data.get("version") != 1 or not all(isinstance(data.get(k), dict) for k in empty if k != "version"):
            raise SettingsError("模型设置版本或格式无效，已保留原文件。",
                                "Invalid settings version or format. The original file is unchanged.")
        return data

    def layers(self, data):
        layers = {"global": data["global"]}
        for scope, key in self.keys.items():
            layers[scope] = data[scope + "s"].get(key, {}) if key else {}
        return layers

    def overrides(self, ignore_project=False, kind=None, data=None):
        layers = self.layers(self.load() if data is None else data)
        if kind:
            relevant = {"CR_REVIEWER", "CR_COUNCIL"}
            if kind == "plan":
                relevant = {"JUDGE", "DESIGNERS", "PLAN_REVIEWER", "PLAN_COUNCIL"}
            layers = {scope: {k: v for k, v in roles.items() if k in relevant}
                      for scope, roles in layers.items()}
        result = layers["global"].copy()
        if not ignore_project and result.keys() - WORKFLOW.keys():
            for role in legacy(self.repo, kind)["project"]:
                result.pop(role, None)
        for level in SCOPES[1:]:
            result.update(layers[level])
        return normalize(result)

    def state(self, data=None):
        if data is None:
            data = self.load()
        base = legacy(self.repo)
        return dict(revision=digest([data, base]), project=str(self.repo), thread=self.thread,
                    task=self.task, scope=self.scope, models=list(self.models.values()),
                    layers=self.layers(data), base=base, presets=data["presets"])

    def change(self, request):
        if not isinstance(request, dict):
            raise SettingsError("请求格式无效。", "Invalid request format.")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.load()
            if self.state(data)["revision"] != request.get("revision"):
                raise Conflict("设置已在别处更改，请刷新后重试。",
                               "Settings changed elsewhere. Reload and try again.")
            action = request.get("action")
            if action == "save":
                scope = request["scope"]
                roles = normalize(request["roles"], self.models)
                if scope == "global":
                    data["global"] = roles
                elif self.keys.get(scope):
                    entries = data[scope + "s"]
                    if roles:
                        entries[self.keys[scope]] = roles
                    else:
                        entries.pop(self.keys[scope], None)
                else:
                    raise SettingsError("此范围不可用。", "This scope is unavailable.")
            elif action in ("preset", "delete"):
                name = request["name"]
                if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 40
                        or name != name.strip() or not name.isprintable()
                        or name in ("__proto__", "prototype", "constructor")):
                    raise SettingsError("请输入 1 至 40 个字符的预设名称。",
                                        "Enter a valid preset name of 1 to 40 characters.")
                if action == "preset":
                    data["presets"][name] = normalize(request["roles"], self.models)
                else:
                    data["presets"].pop(name, None)
            else:
                raise SettingsError("未知操作。", "Unknown action.")
            result = self.state(data)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             delete=False) as f:
                try:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                    os.replace(f.name, self.path)
                finally:
                    Path(f.name).unlink(missing_ok=True)
            return result
